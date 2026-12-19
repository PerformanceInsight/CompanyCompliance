from django.urls import path

from . import certificate_views as certs
from . import register_views as reg
from . import views

urlpatterns = [
    path("", views.landing, name="landing"),
    path("requirements/new/", views.requirement_new, name="requirement_new"),
    path("requirements/<int:pk>/", views.requirement, name="requirement"),
    path("requirements/<int:pk>/edit/", views.requirement_edit, name="requirement_edit"),
    path("registers/", reg.registers_home, name="registers"),
    path("registers/directors/", reg.directors, name="directors"),
    path("registers/directors/<int:pk>/", reg.director_edit, name="director_edit"),
    path("registers/shares/", reg.shares, name="shares"),
    path("registers/shares/classes/<int:pk>/", reg.share_class_edit, name="share_class_edit"),
    path("registers/certificates/", certs.certificate_list, name="certificates"),
    path("registers/certificates/new/", certs.certificate_new, name="certificate_new"),
    path("registers/certificates/check/", certs.certificate_check, name="certificate_check"),
    path("registers/certificates/<int:pk>/", certs.certificate, name="certificate"),
    path("registers/certificates/<int:pk>/pdf/", certs.certificate_specimen, name="certificate_pdf"),
    path("registers/beneficial-ownership/", reg.beneficial, name="beneficial"),
    path("registers/organogram/", reg.organogram, name="organogram"),
    path("registers/mandates/", reg.mandates, name="mandates"),
    path("registers/mandates/<int:pk>/", reg.mandate, name="mandate"),
    path("registers/mandates/<int:pk>/edit/", reg.mandate_edit, name="mandate_edit"),
    path("registers/mandates/holders/<int:pk>/", reg.holder_edit, name="holder_edit"),
    path("parties/", reg.parties, name="parties"),
    path("parties/new/", reg.party_edit, name="party_new"),
    path("parties/<int:pk>/", reg.party_edit, name="party_edit"),
    path("reports/", reg.library, name="library"),
    path("reports/<str:key>/pdf/", reg.report_pdf, name="report_pdf"),
]
