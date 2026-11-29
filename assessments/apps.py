from django.apps import AppConfig


class AssessmentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "assessments"
    verbose_name = "Speech & Grammar Assessments"

    def ready(self):
        import assessments.signals  # noqa: F401
        from hardware.serial_bridge import (
            should_autostart_serial_bridge,
            start_serial_bridge,
        )

        if should_autostart_serial_bridge():
            start_serial_bridge()
