from django.apps import AppConfig


class ComplianceConfig(AppConfig):
    name = "compliance"
    verbose_name = "Company Compliance Insight"

    def ready(self):
        from compliance import certificates

        certificates.connect()
