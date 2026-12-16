"""One-off fixes to .env after an update (run by start.sh and scripts/ubuntu/update.sh; quiet when nothing to do).

- Nov 2026: the app was renamed from "PI - Safety Compliance Tracker" to "Safety Compliance Insight"
  (APP_NAME and the sender name in DEFAULT_FROM_EMAIL)."""
import pathlib

env = pathlib.Path(__file__).resolve().parent.parent / ".env"
if env.exists():
    old = env.read_text()
    new = old.replace("PI - Safety Compliance Tracker", "Safety Compliance Insight")
    if new != old:
        env.write_text(new)   # keeps the file's owner and permissions
        print("Updated the app name in .env to Safety Compliance Insight.")
