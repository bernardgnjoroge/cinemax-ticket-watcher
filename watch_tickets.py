"""
Century Cinemax ticket watcher.

Checks the Garden City movie pages for Avengers: Doomsday and Dune: Part Three
and alerts you the moment the target date (18 Dec 2026) becomes bookable.

How it works: every movie page lists its bookable dates as radio buttons like
  <input wire:click="getShowTimes('20261218')" ...>
so when '20261218' shows up on a page, tickets for the 18th are on sale.

Usage:
  python watch_tickets.py           check once (Task Scheduler runs this)
  python watch_tickets.py --loop 3  keep checking every 3 minutes
  python watch_tickets.py --test    send a test alert to the PC and phone
  python watch_tickets.py --status  show what dates are bookable right now
"""

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

# ---------------------------------------------------------------- settings --
TARGET_DATE = "20261218"                 # YYYYMMDD
KEYWORDS = ["doomsday", "dune"]          # matched against page slugs
CINEMAS = {"garden": "garden-city"}      # slug in URL -> listing page name
# Pages to always check even if the listing page changes:
KNOWN_PAGES = [
    "garden/avengers_doomsday_3d_atmos",
    "garden/dune_part_three_2d_imax",
]
# Phone alerts topic (subscribe to it in the ntfy app). Kept out of the code so the
# GitHub repo can be public: read from the NTFY_TOPIC secret/env, else topic.txt here.
_topic_file = Path(__file__).resolve().parent / "topic.txt"
NTFY_TOPIC = os.environ.get("NTFY_TOPIC") or (
    _topic_file.read_text(encoding="utf-8").strip() if _topic_file.exists() else "")
CLOUD = bool(os.environ.get("GITHUB_ACTIONS"))  # running on GitHub's servers: phone alerts only
OPEN_BROWSER = True                      # open the booking page on the PC when found
FAIL_ALERT_AFTER = 6                     # warn if the site can't be read this many runs in a row
# ---------------------------------------------------------------------------

BASE = "https://centurycinemax.co.ke"
HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "state.json"
LOG_FILE = HERE / "watcher.log"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"


def log(msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"notified": [], "fails": 0, "fail_alerted": False}


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def pretty(slug):
    return slug.split("/", 1)[1].replace("_", " ").title()


def target_label():
    d = dt.datetime.strptime(TARGET_DATE, "%Y%m%d")
    return d.strftime("%a %d %b").upper()


# ------------------------------------------------------------ notifications --
def notify_phone(title, body, url=None, priority="urgent", tags="rotating_light,movie_camera"):
    if not NTFY_TOPIC:
        return
    headers = {"Title": title, "Priority": priority, "Tags": tags}
    if url:
        headers["Click"] = url
        headers["Actions"] = f"view, Book now, {url}"
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}", data=body.encode("utf-8"), headers=headers, method="POST"
    )
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:
        log(f"phone alert failed: {e}")


TOAST_PS = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $x.GetElementsByTagName('text')
$t.Item(0).AppendChild($x.CreateTextNode($env:TOAST_TITLE)) > $null
$t.Item(1).AppendChild($x.CreateTextNode($env:TOAST_BODY)) > $null
$n = [Windows.UI.Notifications.ToastNotification]::new($x)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show($n)
"""


def notify_pc(title, body, url=None, loud=True):
    env = dict(os.environ, TOAST_TITLE=title, TOAST_BODY=body)
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", TOAST_PS],
            env=env, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as e:
        log(f"desktop toast failed: {e}")
    if loud:
        try:
            import winsound
            for _ in range(6):
                winsound.Beep(1400, 250)
                winsound.Beep(1000, 250)
        except Exception:
            pass
    if url and OPEN_BROWSER:
        webbrowser.open(url)


def alert(title, body, url=None, loud=True):
    notify_phone(title, body, url, priority="urgent" if loud else "default")
    if not CLOUD:
        notify_pc(title, body, url, loud)


# ------------------------------------------------------------------ checks --
def find_pages():
    """Known pages plus any Doomsday/Dune page on the cinema listing (catches new formats like IMAX)."""
    pages = list(KNOWN_PAGES)
    for code, listing in CINEMAS.items():
        try:
            html = fetch(f"{BASE}/movies/{listing}")
        except Exception as e:
            log(f"could not read {listing} listing: {e}")
            continue
        for slug in re.findall(rf"/movie/show/({code}/[a-z0-9_]+)", html):
            if any(k in slug for k in KEYWORDS) and slug not in pages:
                pages.append(slug)
    return pages


def dates_on(slug):
    html = fetch(f"{BASE}/movie/show/{slug}")
    return sorted(set(re.findall(r"getShowTimes\('(\d{8})'\)", html)))


def check(status_only=False):
    state = load_state()
    if dt.date.today().strftime("%Y%m%d") > TARGET_DATE:
        log("Target date has passed - nothing left to watch. You can delete the scheduled task.")
        return

    found, ok = [], 0
    for slug in find_pages():
        try:
            dates = dates_on(slug)
            ok += 1
        except Exception as e:
            log(f"{slug}: error {e}")
            continue
        has = TARGET_DATE in dates
        log(f"{slug}: dates {', '.join(dates) or 'none'}{'  <-- TARGET OPEN' if has else ''}")
        if has:
            found.append(slug)

    if status_only:
        return

    if CLOUD:
        # GitHub emails you when a scheduled run fails, so a dead site shows up there
        new = [s for s in found if s not in state["notified"]]
        if new:
            names = ", ".join(pretty(s) for s in new)
            alert(f"TICKETS OPEN for {target_label()}!",
                  f"{names} at Garden City - book now before they sell out.",
                  f"{BASE}/movie/show/{new[0]}")
            state["notified"].extend(new)
            log(f"ALERT SENT: {names}")
            save_state(state)
        if ok == 0:
            sys.exit("could not read any movie page")
        return

    # site health: warn once if nothing could be read for a while
    if ok == 0:
        state["fails"] = state.get("fails", 0) + 1
        if state["fails"] >= FAIL_ALERT_AFTER and not state.get("fail_alerted"):
            alert("Cinema watcher can't reach the site",
                  f"{state['fails']} failed checks in a row. Check {BASE} yourself.", BASE, loud=False)
            state["fail_alerted"] = True
    else:
        state["fails"], state["fail_alerted"] = 0, False

    new = [s for s in found if s not in state["notified"]]
    if new:
        names = ", ".join(pretty(s) for s in new)
        url = f"{BASE}/movie/show/{new[0]}"
        alert(f"TICKETS OPEN for {target_label()}!",
              f"{names} at Garden City - book now before they sell out.", url)
        state["notified"].extend(new)
        log(f"ALERT SENT: {names}")
    save_state(state)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=float, metavar="MINUTES", help="keep checking every N minutes")
    ap.add_argument("--test", action="store_true", help="send a test alert")
    ap.add_argument("--status", action="store_true", help="print bookable dates and exit")
    a = ap.parse_args()

    if a.test:
        alert("Cinema watcher test", "If you see this, alerts work. Tap to open the Dune page.",
              f"{BASE}/movie/show/{KNOWN_PAGES[1]}")
        log("test alert sent")
        return
    if a.status:
        check(status_only=True)
        return
    if a.loop:
        while True:
            try:
                check()
            except Exception as e:
                log(f"check crashed: {e}")
            time.sleep(a.loop * 60)
    check()


if __name__ == "__main__":
    main()
