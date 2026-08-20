# spotify-morning-commute

Queues your commute audio on Spotify: latest "NPR News Now" episode, then
the latest episode of your weekday's second show (Mon/Wed/Fri: "What A Day",
Tue/Thu: "Marketplace"), then starts a music playlist as the follow-on
context. Exits quietly on weekends.

Show IDs are never hardcoded — they're resolved at runtime via `/search`
and confirmed via `/shows/{id}/episodes`.

## 1. Spotify developer dashboard setup

1. Go to https://developer.spotify.com/dashboard and log in.
2. Click **Create app**.
   - App name / description: anything (e.g. "Morning Commute CLI").
   - Redirect URI: `http://127.0.0.1:8888/callback` — must match exactly,
     including the port. If you change `SPOTIFY_REDIRECT_URI` later, update
     it here too.
   - APIs used: check **Web API**.
3. Save, then open the app's **Settings** and copy the **Client ID**.
   This flow uses Authorization Code + PKCE, so there's no client secret to
   manage — never generate or paste one into this project.
4. Your Spotify account needs **Premium** — playback/queue control (steps 3
   and 4 of what this tool does) requires it. Free accounts can still search
   and browse but will get `403 PREMIUM_REQUIRED`.

## 2. Install

```bash
cd spotify-morning-commute
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export SPOTIFY_CLIENT_ID=your_client_id_from_the_dashboard
```

## 3. First run (one-time browser consent)

```bash
python3 -m spotify_commute --dry-run
```

This opens your browser once to approve the three scopes
(`user-modify-playback-state`, `user-read-playback-state`,
`user-read-playback-position`) against the localhost redirect. After you
approve, the refresh token is saved to `~/.spotify-commute/token.json`
(outside the repo, mode `0600`) and future runs are silent — a 401 triggers
a silent refresh-and-retry, so you won't see the browser again unless you
revoke access or delete that file.

## Usage

```bash
python3 -m spotify_commute                      # queue + play, for real
python3 -m spotify_commute --dry-run            # resolve episodes, print the plan, queue nothing
python3 -m spotify_commute --show-devices       # list Spotify Connect devices and their IDs
python3 -m spotify_commute --device "My Phone"  # target one device explicitly
```

### Targeting a device

By default the tool acts on whatever Spotify currently considers the
*active* device, which is the usual cause of `404 NO_ACTIVE_DEVICE` — a
phone that hasn't played anything since last night often doesn't count.

`--device` takes either a device ID or a device name (case-insensitive)
from `--show-devices` and passes it to the playback calls, which *transfers*
playback to that device rather than requiring it to already be active.
`$SPOTIFY_DEVICE` sets the same thing, which is what the scheduled run
should use since there's nowhere to type a flag; `--device` overrides it.

A name is generally the better choice — device IDs change when Spotify is
reinstalled, names usually don't. If the name matches more than one device,
or matches none, the tool prints the full device list and exits rather than
guessing.

Every URI actually queued is appended to `~/.spotify-commute/queue_log.jsonl`
(one JSON object per line: timestamp, uri, name). There's no Spotify API to
read or clear the queue, so this log is the only record — check it if you
want to confirm what went out.

## Errors you'll actually hit

- **`403 PREMIUM_REQUIRED`** — printed as: *"Spotify Premium is required for
  queueing/playback control on this account."* No stack trace. Nothing to
  do here except have Premium on the account tied to `SPOTIFY_CLIENT_ID`'s
  login.
- **`404 NO_ACTIVE_DEVICE`** — printed as: *"No active Spotify device. Open
  Spotify on your phone (or any device) so it registers as active, then run
  this again."* Spotify Connect needs a device that's already playing or
  recently active; a cold app on a locked phone often isn't enough. Open
  the app, let it show something (even paused), then re-run. Use
  `--show-devices` to see what Spotify currently sees, and `--device` (or
  `$SPOTIFY_DEVICE`) to target one directly — that transfers playback to it
  and usually sidesteps this error entirely, which is why the scheduled
  configs set it.

Everything else surfaces as a plain message and a non-zero exit code, never
a traceback: network failures and unresolvable show names print
`Spotify API error: ...`, and authorization problems (expired or revoked
refresh token, a busy redirect port, an abandoned browser approval) print
`Authorization problem: ...`. A revoked refresh token re-opens the browser
for consent automatically rather than failing.

## Scheduling

The script itself checks the weekday and exits immediately (exit 0, no
queueing) on Saturday/Sunday, so it's safe to schedule daily — the
weekday restriction in the plist/cron below is just to avoid a needless
wakeup.

### macOS (launchd)

1. Edit `deploy/com.robinletim.spotify-commute.plist`: set
   `WorkingDirectory` to your checkout path, the `ProgramArguments`
   interpreter to that same path's `.venv/bin/python3`, `SPOTIFY_CLIENT_ID`
   to your real client ID, and `SPOTIFY_DEVICE` to the device you want it to
   wake (or delete that key to use whatever is active). The venv interpreter
   matters — `/usr/bin/python3` can't see the `requests` you installed into
   `.venv`.
2. Copy it and load it:

   ```bash
   cp deploy/com.robinletim.spotify-commute.plist ~/Library/LaunchAgents/
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.robinletim.spotify-commute.plist
   ```

   (Older macOS: `launchctl load ~/Library/LaunchAgents/com.robinletim.spotify-commute.plist`)

   To remove: `launchctl bootout gui/$(id -u)/com.robinletim.spotify-commute`

   Logs land at `/tmp/spotify-commute.log` and `.err`.

### Linux (cron)

Edit the paths and client ID in `deploy/crontab.txt`, then install with:

```bash
(crontab -l 2>/dev/null; echo "45 7 * * 1-5 cd /path/to/spotify-morning-commute && SPOTIFY_CLIENT_ID=your_client_id /path/to/spotify-morning-commute/.venv/bin/python3 -m spotify_commute >> $HOME/.spotify-commute/cron.log 2>&1") | crontab -
```

cron doesn't source your shell profile, so the client ID and the full
interpreter path have to be explicit in the crontab line itself, as above.
Use `.venv/bin/python3`, not `/usr/bin/python3` — the system python can't
see the `requests` installed into your venv.

## Notes on how it queues

The call order is deliberate and is *not* the obvious one:

1. `PUT /v1/me/player/play` with the playlist `context_uri`
2. `POST /v1/me/player/queue` — NPR episode
3. `POST /v1/me/player/queue` — second show episode
4. `POST /v1/me/player/next`

The playlist has to start *first*. Starting a playback context discards
whatever is sitting in the user queue, so queueing the news and then
starting the playlist would throw the news away and drop you straight into
music. Instead the context is established, the two episodes are queued on
top of it, and a single skip drops playback into the queue. Net result:
NPR → second show → the playlist keeps going.

`POST /v1/me/player/queue` also doesn't guarantee ordering when mixed with
other Player endpoints, so the calls are spaced with a short sleep, and
every URI sent is written to the queue log — there's no API to read the
queue back and confirm.

## Security

- No client secret exists for this app type (PKCE) — don't add one.
- `token.json` and `queue_log.jsonl` are written to `~/.spotify-commute/`,
  outside this repo. `.gitignore` also excludes them by name/pattern in
  case `SPOTIFY_COMMUTE_HOME` is ever pointed at a path inside the checkout.
- To revoke access entirely, remove the app under your Spotify account's
  [connected apps](https://www.spotify.com/account/apps/) and delete
  `~/.spotify-commute/token.json`.
