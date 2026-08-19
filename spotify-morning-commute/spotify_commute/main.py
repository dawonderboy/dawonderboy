"""Queue the morning-commute news episodes and start the follow-on playlist."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time

from . import config
from .client import NoActiveDeviceError, PremiumRequiredError, SpotifyAPIError, SpotifyClient
from .pkce import AuthError, TokenManager
from .weekday import Weekend, second_show_for


def _log_queued(uri: str, name: str) -> None:
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    entry = {"timestamp": dt.datetime.now().isoformat(timespec="seconds"), "uri": uri, "name": name}
    with config.QUEUE_LOG_PATH.open("a") as f:
        f.write(json.dumps(entry) + "\n")
    print(f"Queued: {name} ({uri})")


def _print_device_help() -> None:
    print(
        "No active Spotify device. Open Spotify on your phone (or any "
        "device) so it registers as active, then run this again.\n"
        "Tip: --show-devices lists what Spotify currently sees."
    )


def run(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Queue the morning commute audio on Spotify.")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Resolve episodes and print the plan without queueing or playing anything.",
    )
    parser.add_argument(
        "--show-devices", action="store_true",
        help="List available Spotify Connect devices and their IDs, then exit.",
    )
    args = parser.parse_args(argv)

    try:
        client = SpotifyClient(TokenManager(config.CLIENT_ID))

        if args.show_devices:
            devices = client.devices()
            if not devices:
                print("No devices found. Open Spotify on a device first.")
                return 0
            for d in devices:
                marker = " (active)" if d.get("is_active") else ""
                print(f"{d['id']}  {d['name']}  [{d['type']}]{marker}")
            return 0

        today = dt.date.today()
        try:
            second_show_name = second_show_for(today)
        except Weekend as weekend:
            print(str(weekend))
            return 0

        npr_show = client.find_show(config.NPR_SHOW_NAME)
        npr_episode = client.newest_episode(npr_show)

        second_show = client.find_show(second_show_name)
        second_episode = client.newest_episode(second_show)

        print(f"Today is {today.strftime('%A')}: {config.NPR_SHOW_NAME} -> {second_show_name}")
        print(f"  1. queue {npr_episode.name} ({npr_episode.uri}) released {npr_episode.release_date}")
        print(f"  2. queue {second_episode.name} ({second_episode.uri}) released {second_episode.release_date}")
        print(f"  3. play  {config.MORNING_PLAYLIST_URI}")

        if args.dry_run:
            print("Dry run: nothing was queued or played.")
            return 0

        # Sequenced deliberately with a pause between queue calls: Spotify
        # doesn't guarantee ordering when queue calls interleave with other
        # Player endpoints, and there's no API to read the queue back to
        # verify it, so we log every URI we send instead.
        client.queue(npr_episode.uri)
        _log_queued(npr_episode.uri, npr_episode.name)
        time.sleep(config.QUEUE_SLEEP_SECONDS)

        client.queue(second_episode.uri)
        _log_queued(second_episode.uri, second_episode.name)
        time.sleep(config.QUEUE_SLEEP_SECONDS)

        client.start_playback(config.MORNING_PLAYLIST_URI)
        print(f"Started playback context: {config.MORNING_PLAYLIST_URI}")
        return 0

    except PremiumRequiredError:
        print("Spotify Premium is required for queueing/playback control on this account.")
        return 1
    except NoActiveDeviceError:
        _print_device_help()
        return 1
    except AuthError as e:
        print(f"Authorization problem: {e}")
        return 1
    except SpotifyAPIError as e:
        print(f"Spotify API error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(run())
