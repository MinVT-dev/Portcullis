# If you think it was hacked

Use this when something happened that you didn't do: a server was stopped or a console command ran that nobody remembers, the bot posted something odd, a token or password showed up where it shouldn't, or a package you installed turned out to be poisoned. Work top to bottom. Each step is short.

You don't need to be sure. Rotating secrets costs a few minutes. A leaked one costs your servers.

## 1. Stop the damage (1 minute)

1. In Discord, an owner runs **`/admin lockdown on`**. Nobody but the bot's owners can use staff powers until it's turned off. If the bot isn't answering, skip to step 2.
2. If you suspect the bot itself is running attacker code, stop it: `sudo systemctl stop portcullis` on Linux, or close its window or end its task on Windows. Don't just rely on lockdown for that case.

## 2. Look before you change anything (5 minutes)

- **`/audit`** (or the audit channel, if you set one) shows who did what through Portcullis, refused attempts included. Filter `result: denied` for attempts that were blocked.
- **`/admin security`** shows the AMP account's grants, who runs the bot, file permissions, quick commands (read each one), and the roles holding powers.
- **AMP's own log** in the panel shows everything the bot's account did, and anything done with the same account from elsewhere.
- **The bot's log**: `data/logs/portcullis.log`. Passwords and tokens are masked in it.

Write down what you find (times, names, ids) before you start changing things.

## 3. Rotate the secrets

Rotate everything the bot ever held, in this order. The Discord token is the one that lets someone act as the bot in your server, so it goes first.

### Discord token

1. [Discord Developer Portal](https://discord.com/developers/applications), your application, **Bot**, **Reset Token**. The old token stops working at once.
2. Store the new one without typing it anywhere visible:
   - `python -m portcullis secrets rotate DISCORD_TOKEN` (keeps the old value so `rollback` can restore it if you typed it wrong), or
   - on a Linux server, replace the contents of the file named by `DISCORD_TOKEN_FILE`.
3. Never paste a token into Discord, an issue or a chat. If you did, reset it again.

### The bot's AMP password

1. In the AMP panel, change the bot account's password (or delete and recreate the account with a small role: [HARDENING.md](HARDENING.md)).
2. `python -m portcullis secrets rotate AMP_PASSWORD`, or replace the file named by `AMP_PASSWORD_FILE`.
3. In the panel, end the account's other sessions if it lists them.

### Other accounts

- If the bot ran as an administrator, or its AMP account had full access (`>`), treat **every** panel account as exposed: change their passwords too.
- If Portcullis shared a machine with other services, change anything stored on that machine.

Then start the bot and run `python -m portcullis --check`. If it can't log in, `python -m portcullis secrets rollback NAME` puts back the value from before the last rotate while you fix the typo.

## 4. Remove what an attacker could have left behind

- **Quick commands and game commands**: in `/setup server`, read the quick commands, game commands, moderation commands, blocked commands and hidden console lines of every server (owners only). Remove anything you didn't write. Anyone with Manage Server could have changed these before they became owner-only.
- **Roles**: in `/setup bot`, **Who can do what (owners)**, and each server's **Server operators**, check which roles hold powers. In Discord's Server Settings, check which roles have Manage Server or Administrator, and who holds them.
- **Bot owners**: make sure `PORTCULLIS_OWNER_IDS` lists only people you trust. A hijacked owner account can do everything.
- **Settings imports**: `/admin import` changes settings. Check `/audit` for `admin.import`.
- **Game servers**: check each server's console history in AMP, scheduled tasks and installed mods for commands or files you didn't add.

## 5. Check the machine

- **Poisoned package?** Reinstall from the lock: `python -m pip install --require-hashes --no-deps --only-binary=:all: -r requirements.lock`, then `python -m portcullis --check` and look at "Installed packages". If you installed something outside the lock, assume that's the source: remove the virtual environment and make a fresh one.
- **Run as root or Administrator?** Treat the machine as compromised. Rebuild it or restore from a backup you trust, and run the bot as its own low-rights user next time ([HARDENING.md](HARDENING.md)).
- **Files**: on Linux, `ls -la` the bot's folder. Anything owned by another user, or world-readable, is a finding.

## 6. Turn lockdown off

When you've rotated, cleaned up and know why it happened (or have decided to keep watching): an owner runs **`/admin lockdown off`**. Staff powers work again. It's announced in the staff channel.

## 7. Afterwards

- Write down what happened and what you changed, for the next time and for your moderators.
- Fix the cause: a small AMP role, a low-rights user, fewer owners, a bot role without Administrator ([HARDENING.md](HARDENING.md)).
- If it's a vulnerability in Portcullis itself, tell us privately: [SECURITY.md](../SECURITY.md).
- Keep `/admin security` in your routine. It's quick.

## What Portcullis can't tell you

- It can't see what someone did in the AMP panel or on the machine directly, only what went through the bot.
- Rotating the Discord token doesn't undo what was already done with it. Check the Discord audit log (Server Settings, Audit Log) for changes made by the bot's user.
- Lockdown stops people, not code already running inside the bot. If you think the bot itself was compromised, step 1.2 is the one that matters.
