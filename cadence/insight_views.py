"""Reports › Insights (meeting metrics) and Attendance and Punctuality. Figures in cadence/insights.py."""
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from cadence import access, insights
from cadence.views import module_view


def _filters(request):
    node = request.org_node
    types = insights.meeting_types(node)
    mtype = types.filter(pk=request.GET.get("type")).first() if request.GET.get("type", "").isdigit() else None
    key = request.GET.get("period", "6")
    if key not in dict(insights.PERIODS):
        key = "6"
    return {"level": node, "types": types, "mtype": mtype, "period_key": key, "periods": insights.PERIODS,
            "is_manager": access.is_manager(request.user)}


@module_view
def insights_page(request):
    f = _filters(request)
    rates = request.user.has_perm("org.view_rates")
    data = insights.overview(request.user, f["level"], f["mtype"], f["period_key"], rates=rates)
    chart = "cost" if rates else "man_hours"
    top = max([float(m[chart]) for m in data["months"]] + [0])
    top_days = max([m["days_open"] or 0 for m in data["months"]] + [0])
    for m in data["months"]:
        m["h"] = round(float(m[chart]) / top * 100) if top else 0
        m["h_days"] = round((m["days_open"] or 0) / top_days * 100) if top_days else 0
    return render(request, "cadence/insights.html", {**f, "d": data, "chart": chart, "tab": "insights"})


@module_view
def attendance_page(request):
    f = _filters(request)
    if not f["is_manager"]:
        raise PermissionDenied
    data = insights.attendance(request.user, f["level"], f["mtype"], f["period_key"])
    return render(request, "cadence/attendance.html", {**f, "d": data, "tab": "attendance"})
