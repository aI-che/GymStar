"""The 5 roles are reference data, not seed data (docs/04 K23): every user needs a role_id."""

from django.db import migrations

# Frozen copy of apps.accounts.roles.ROLES (a test asserts they are equal).
# role_name: (description, can_manage_billing, can_manage_classes, can_assign_workouts)
ROLES = {
    "Owner": (
        "Gym owner; full access. The only role that edits roles and plan prices "
        "and reads audit logs (read-only).",
        True,
        True,
        True,
    ),
    "Manager": ("Manages members, classes and billing.", True, True, False),
    "Receptionist": ("Front desk: registrations, payments and check-ins.", True, False, False),
    "Trainer": ("Runs classes and assigns workout programs to members.", False, False, True),
    "Member": ("Gym member.", False, False, False),
}


def add_roles(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    db = schema_editor.connection.alias
    Role.objects.using(db).bulk_create(
        Role(
            role_name=name,
            description=description,
            can_manage_billing=billing,
            can_manage_classes=classes,
            can_assign_workouts=workouts,
        )
        for name, (description, billing, classes, workouts) in ROLES.items()
    )


def remove_roles(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    Role.objects.using(schema_editor.connection.alias).filter(role_name__in=ROLES).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0002_identity_and_fk_actions"),
    ]

    operations = [
        migrations.RunPython(add_roles, reverse_code=remove_roles),
    ]
