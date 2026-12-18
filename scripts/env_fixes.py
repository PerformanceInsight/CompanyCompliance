"""One-off fixes to .env after an update (run by start.sh and scripts/ubuntu/update.sh; quiet when nothing to do).

Add a fix here when a setting is renamed, so old .env files keep working."""
import pathlib

env = pathlib.Path(__file__).resolve().parent.parent / ".env"
FIXES = [   # (old text, new text, message)
    ("APP_NAME=Cadence & Compliance Insight", "APP_NAME=Compliance Insight",
     "APP_NAME renamed to Compliance Insight in .env."),
    ("DEFAULT_FROM_EMAIL=Cadence & Compliance Insight <", "DEFAULT_FROM_EMAIL=Compliance Insight <",
     "Email sender name renamed to Compliance Insight in .env."),
]

if env.exists():
    old = env.read_text()
    new = old
    for before, after, message in FIXES:
        if before in new:
            new = new.replace(before, after)
            print(message)
    if new != old:
        env.write_text(new)   # keeps the file's owner and permissions
