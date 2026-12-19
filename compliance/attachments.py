"""Attachments in the registers: the papers behind a party (ID copy, proof of address, consent to act, CoR39, trust
deed ...) and behind a mandate (the signed bank mandate form, the board resolution ...) and behind a suretyship (the signed deed,
the release letter).

Person and entity documents live on the Party, which every register links to, so they show from the directors,
securities, beneficial ownership and mandates registers without uploading them twice (Johann, 2026-12-19).
Mandates and suretyships have their own documents.

They are ordinary `records.Document`s attached to the record (section "register", `doc_type` = a key from TYPES),
so they are versioned, hashed, never deleted and handed out only by `records.views.download`. A restricted file
(personal information) opens only for people who may see party details (`compliance.view_party_details`,
Administrators by default); the ID, address and signature types are always restricted.

Kinds are in URLs and document type keys are stored on documents: never rename one; add new ones.
"""
from django.contrib.contenttypes.models import ContentType

from compliance import registers
from compliance.models import DirectorEntry, Mandate, Party, Suretyship
from records import documents
from records.models import Document

SECTION = "register"

OTHER = ("other", "Other")
TYPES = {
    "party": [("id_copy", "ID or passport copy"), ("proof_of_address", "Proof of address"),
              ("consent", "Consent to act as director"), ("cor39", "CoR39 notice of change"),
              ("resignation", "Resignation or removal letter"), ("specimen_signature", "Specimen signature"),
              ("transfer_form", "Securities transfer form (CM42)"), ("bo_declaration", "Beneficial ownership declaration"),
              ("registration", "Registration certificate"), ("trust_deed", "Trust deed"),
              ("letter_of_authority", "Letter of authority"), OTHER],
    "mandate": [("signed_mandate", "Signed mandate form"), ("resolution", "Board resolution"),
                ("bank_confirmation", "Bank confirmation"), ("power_of_attorney", "Power of attorney"),
                ("delegation", "Delegation of authority"), OTHER],
    "surety": [("signed_suretyship", "Signed suretyship"), ("facility_letter", "Facility letter or credit "
                                                                               "application"),
               ("release_letter", "Release letter"), ("cancellation", "Cancellation confirmation"), OTHER],
}
ALWAYS_RESTRICTED = {"id_copy", "proof_of_address", "specimen_signature"}

MODELS = {"party": Party, "mandate": Mandate, "surety": Suretyship}
# who may add files: the change permission of the record
PERMS = {"party": "compliance.change_party", "mandate": "compliance.change_mandate",
         "surety": "compliance.change_suretyship"}


def get(kind, pk):
    if kind not in MODELS:
        raise LookupError(kind)
    return MODELS[kind].objects.get(pk=pk)


def type_label(kind, key):
    return dict(TYPES.get(kind, [])).get(key) or dict(t for ts in TYPES.values() for t in ts).get(key) or "Document"


def may_add(user, kind):
    return user.has_perm("records.add_document") and user.has_perm(PERMS[kind])


def add(kind, obj, upload, *, doc_type, title="", restricted=False, user=None, replaces=None):
    if doc_type not in dict(TYPES[kind]):
        raise ValueError("Choose the document type.")
    if replaces is not None and (replaces.attached_type_id != ContentType.objects.get_for_model(obj).pk
                                 or replaces.attached_id != str(obj.pk)):
        raise ValueError("That file belongs to another entry.")
    restricted = bool(restricted) or doc_type in ALWAYS_RESTRICTED
    return documents.store(upload, title=title or type_label(kind, doc_type), user=user, attached_to=obj,
                           section=SECTION, replaces=replaces, restricted=restricted, doc_type=doc_type)


def files(obj, user=None, current_only=True):
    """Current files of one entry; with a user, restricted ones they may not open are marked `.hidden`."""
    out = list(documents.for_record(obj, current_only).filter(section=SECTION).select_related("uploaded_by"))
    for d in out:
        d.type_label = type_label("", d.doc_type)
        d.hidden = user is not None and not documents.may_open(user, d)
    return out


def _by_entry(objs):
    objs = [o for o in objs if o is not None]
    if not objs:
        return {}
    out = {}
    by_type = {}
    for o in objs:
        by_type.setdefault(ContentType.objects.get_for_model(o).pk, set()).add(str(o.pk))
    for ct, ids in by_type.items():
        for d in Document.objects.filter(attached_type_id=ct, attached_id__in=ids, current=True, section=SECTION):
            out.setdefault((ct, d.attached_id), []).append(d)
    return out


def mark(objs):
    """Sets `.file_count` on each entry (for the Files buttons) with one query per model."""
    objs = list(objs)
    found = _by_entry(objs)
    for o in objs:
        o.file_count = len(found.get((ContentType.objects.get_for_model(o).pk, str(o.pk)), []))
    return objs


# ---------------------------------------------------------------- for the register reports and the pack

def _labelled(pairs, can_see_details):
    """[(entry label, obj)] → [(label, Document)], restricted files only for people who may see details."""
    found = _by_entry([o for _, o in pairs])
    out, seen = [], set()
    for label, o in pairs:
        if o is None:
            continue
        for d in sorted(found.get((ContentType.objects.get_for_model(o).pk, str(o.pk)), []),
                        key=lambda d: d.uploaded):
            if d.pk in seen or (d.restricted and not can_see_details):
                continue
            seen.add(d.pk)
            out.append((label, d))
    return out


def for_report(key, company, at, can_see_details=True):
    """[(label, Document)] behind the register report `key` as at `at`: the files of the parties on it (and of the
    mandates in force), uploaded by then."""
    pairs = []
    if key == "directors":
        current, pending = registers.directors(company, at)
        ended = DirectorEntry.objects.filter(company=company, ceased__isnull=False, ceased__lte=at).select_related(
            "party")
        pairs = [(e.party.name, e.party) for e in [*current, *pending, *ended]]
    elif key == "securities":
        pairs = [(r["party"].name, r["party"]) for r in registers.holders(company, at)]
    elif key == "beneficial":
        def walk(node):
            for o in node["owners"]:
                pairs.append((o["party"].name, o["party"]))
                if not o["loop"]:
                    walk(o)
        walk(registers.tree(registers.party_for_company(company), at))
    elif key == "mandates":
        in_force, _ = registers.mandates(company, at)
        for m in in_force:
            pairs.append((m.name, m))
            pairs += [(h.party.name, h.party) for h in m.current]
    elif key == "sureties":
        pairs = [(f"{s.surety.name} for {s.creditor}", s) for s in registers.suretyships(company, at)]
    return [(label, d) for label, d in _labelled(pairs, can_see_details) if d.uploaded.date() <= at]


REPORT_KEYS = ["directors", "securities", "beneficial", "mandates", "sureties"]


def for_pack(company, at, can_see_details=True):
    out, seen = [], set()
    for key in REPORT_KEYS:
        for label, d in for_report(key, company, at, can_see_details):
            if d.pk not in seen:
                seen.add(d.pk)
                out.append((f"{label}: {d.title}", d))
    return out
