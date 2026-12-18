"""Requirement templates of the country packs, and the default compliance types of a new company.

A template only fills in the New Requirement form (name, type, frequency, evidence, what it is, a suggested next due
date); the company checks it and saves its own requirement. Template keys are stored on requirements
(`Requirement.template`): never rename one. Wording is a short pointer, not legal advice: the descriptions say to
check with the accountant or company secretary where it depends on the company.
"""
import calendar
from dataclasses import dataclass
from datetime import date

DEFAULT_TYPES = ["Legal", "Financial", "Tax", "Governance", "Health and Safety"]


@dataclass(frozen=True)
class Template:
    key: str
    name: str
    type_name: str
    frequency: str
    evidence: str = "document"
    description: str = ""
    due: str = ""                  # how to suggest the next due date (see suggest_due)
    meeting_type: str = ""         # for evidence "minutes": the default meeting type's name
    report: str = ""               # for evidence "report": the register report (compliance/reports.py key)


ZA = [
    Template("za_annual_return", "Annual Return (CIPC)", "Legal", "yearly",
             description="File the annual return with CIPC within 30 business days after the anniversary of the "
                         "company's date of incorporation (Companies Act s33). Evidence: the CIPC confirmation."),
    Template("za_beneficial_ownership", "Beneficial Ownership Filing (CIPC)", "Legal", "yearly",
             description="File the beneficial ownership register with CIPC with the annual return, and again "
                         "within 10 business days of any change in beneficial ownership. Evidence: the CIPC "
                         "confirmation."),
    Template("za_afs", "Annual Financial Statements Approved", "Financial", "yearly", due="fye+6",
             description="Prepare the annual financial statements within six months after the financial year end "
                         "(Companies Act s30), audited or independently reviewed where required, and approved by "
                         "the board."),
    Template("za_agm", "Annual General Meeting Held", "Governance", "yearly", evidence="minutes",
             meeting_type="Shareholders",
             description="Public companies, and private companies whose MOI asks for one: hold an AGM within 15 "
                         "months of the previous one (Companies Act s61). Closes itself when the signed minutes of "
                         "the meeting are stored."),
    Template("za_board_meetings", "Board Meetings Held", "Governance", "quarterly", evidence="minutes",
             meeting_type="Board",
             description="Hold board meetings as the MOI or board charter asks. Closes itself when the signed "
                         "minutes of a board meeting are stored."),
    Template("za_directors_register", "Directors Register Up to Date", "Governance", "ongoing", evidence="report",
             report="directors",
             description="Keep a register of the directors, with their details and changes (Companies Act s24). "
                         "Evidence: the register report, made from Registers › Directors."),
    Template("za_securities_register", "Securities Register Up to Date", "Governance", "ongoing", evidence="report",
             report="securities",
             description="Keep the securities (share) register of every issue and transfer of shares (Companies "
                         "Act s50). Evidence: the register report, made from Registers › Shareholders and Shares."),
    Template("za_mandates_register", "Mandates Register Up to Date", "Governance", "ongoing", evidence="report",
             report="mandates",
             description="Keep a record of who may sign for and bind the company: bank mandates, delegations of "
                         "authority and powers of attorney. Evidence: the register report, made from Registers › "
                         "Mandates."),
    Template("za_information_officer", "Information Officer Registered (POPIA)", "Legal", "ongoing",
             description="Register the information officer, and any deputies, with the Information Regulator "
                         "(POPIA s55). Evidence: the registration confirmation."),
    Template("za_emp201", "PAYE, UIF and SDL Return (EMP201)", "Tax", "monthly", due="emp201",
             description="Submit the EMP201 and pay PAYE, UIF and SDL by the 7th of the following month (the last "
                         "business day before it when the 7th is not one)."),
    Template("za_emp501", "Employer Reconciliation (EMP501)", "Tax", "half_yearly", due="emp501",
             description="Interim reconciliation by 31 October and the annual one by 31 May, with the IRP5 and "
                         "IT3(a) certificates."),
    Template("za_vat201", "VAT Return (VAT201)", "Tax", "2_monthly", due="vat201",
             description="Submit the VAT return for each tax period (usually every two months; monthly for "
                         "category C) by the 25th of the month after it, or the last business day of the month when "
                         "filed on eFiling. Remove if the company is not a VAT vendor."),
    Template("za_irp6", "Provisional Tax (IRP6)", "Tax", "half_yearly", due="irp6",
             description="First provisional tax payment six months into the year of assessment, the second at the "
                         "financial year end. Check the dates with your tax practitioner."),
    Template("za_itr14", "Income Tax Return (ITR14)", "Tax", "yearly", due="fye+12",
             description="Submit the company income tax return within 12 months after the financial year end."),
    Template("za_roe", "Return of Earnings (COIDA)", "Legal", "yearly", due="31-05",
             description="Submit the annual return of earnings to the Compensation Fund (usually by 31 May; the "
                         "Fund publishes the dates each year) and keep the letter of good standing current."),
    Template("za_bbbee", "B-BBEE Certificate or Affidavit", "Legal", "yearly",
             description="Keep a valid B-BBEE verification certificate or sworn affidavit. Due date = the date the "
                         "current one expires."),
    Template("za_wsp_atr", "Workplace Skills Plan and Annual Training Report", "Legal", "yearly", due="30-04",
             description="Submit the WSP and ATR to the SETA by 30 April (employers paying SDL)."),
    Template("za_employment_equity", "Employment Equity Report", "Legal", "yearly", due="15-01",
             description="Designated employers: submit the employment equity report (EEA2 and EEA4) online by 15 "
                         "January."),
    Template("za_hs_representatives", "Health and Safety Representatives Appointed", "Health and Safety", "ongoing",
             description="Workplaces with more than 20 employees: appoint health and safety representatives in "
                         "writing (OHS Act s17). Evidence: the signed appointments."),
]

PACKS = {"ZA": ZA}


def templates(country):
    return PACKS.get(country or "ZA", [])


def get(country, key):
    return next((t for t in templates(country) if t.key == key), None)


# -- suggested next due date

def add_months(d, months):
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _month_end(y, m):
    return date(y, m, calendar.monthrange(y, m)[1])


def _next_fixed(today, day, month):
    d = date(today.year, month, day)
    return d if d >= today else date(today.year + 1, month, day)


def _fye(today, fye_month):
    """The most recent financial year end on or before today."""
    end = _month_end(today.year, fye_month)
    return end if end <= today else _month_end(today.year - 1, fye_month)


def suggest_due(template, today, fye_month=None):
    """A suggested next due date for the New Requirement form (the user checks it), or None."""
    rule = template.due
    if not rule:
        return None
    if rule.startswith("fye+"):
        if not fye_month:
            return None
        y, m = divmod(fye_month - 1 + int(rule[4:]), 12)
        d = _month_end(_fye(today, fye_month).year + y, m + 1)
        while d < today:
            d = _month_end(d.year + 1, d.month)
        return d
    if rule == "emp201":
        d = date(today.year, today.month, 7)
        return d if d >= today else add_months(d, 1)
    if rule == "emp501":
        return min(_next_fixed(today, 31, 5), _next_fixed(today, 31, 10))
    if rule == "vat201":
        d = date(today.year, today.month, 25)
        return d if d >= today else add_months(d, 1)
    if rule == "irp6":
        if not fye_month:
            return None
        end = _month_end(today.year, fye_month)
        options = [end, add_months(end, -6), add_months(end, 6), add_months(end, 12)]
        options = [_month_end(d.year, d.month) for d in options]
        return min(d for d in options if d >= today)
    day, month = (int(x) for x in rule.split("-"))
    return _next_fixed(today, day, month)
