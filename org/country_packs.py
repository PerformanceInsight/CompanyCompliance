"""Country packs: defaults for one country. Loaded into each account by the org data migrations; a new version is a
new entry here plus a data migration (companies move on when an admin chooses the new version).

Keys under "defaults" are setting keys (org/rules.py): a company's own value wins, then its pack, then the rule's
own default.
"""

PACKS = [
    {
        "country": "ZA",
        "name": "South Africa",
        "version": 1,
        "published": "2026-12-16",
        "defaults": {
            # Companies Act 71 of 2008, s65: ordinary resolution more than 50%, special resolution at least 75%
            "ordinary_resolution_percent": 50,
            "special_resolution_percent": 75,
            # Alerts before a compliance due date (days), then daily once overdue
            "alert_days_before": [60, 30, 14, 1],
            "alert_after_due": "daily",
            # Minutes and resolutions are signed with ordinary electronic signatures (Zoho Sign or in-app) unless a
            # law or the company asks for an advanced one (ECTA s13: TrustFactory through Zoho Sign)
            "signature_minutes": "electronic",
            "signature_resolutions": "electronic",
            # Recordings: kept 12 months unless the company chooses longer (up to 18)
            "recording_retention_months": 12,
        },
    },
]
