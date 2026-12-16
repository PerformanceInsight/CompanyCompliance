from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Core"

    def ready(self):
        from django.conf import settings
        from django.contrib import admin

        admin.site.site_header = settings.APP_NAME
        admin.site.site_title = settings.APP_NAME
        admin.site.index_title = "Setup"
        admin.site.site_url = "/"
        from . import security  # remembers when someone signed in (session time limit); writes the security log

        security.connect()
        from . import licence  # licence limits on clients, business units, sites and resources

        licence.connect()
