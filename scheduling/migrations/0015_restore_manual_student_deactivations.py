from django.db import migrations
from django.utils import timezone


def restore_manual_deactivations(apps, schema_editor):
    User = apps.get_model('scheduling', 'User')
    AuditLog = apps.get_model('scheduling', 'AuditLog')
    database = schema_editor.connection.alias
    audit = AuditLog.objects.using(database)
    changes = audit.filter(
        action='status_change', entity_type='User', payload__scope='student_access_restore',
    ).order_by('pk').values_list('pk', 'entity_id', 'payload')
    original_activity = {
        user_id: (entry_id, payload.get('previous_login_active'))
        for entry_id, user_id, payload in changes
    }
    originally_inactive = {
        user_id: entry_id
        for user_id, (entry_id, was_active) in original_activity.items()
        if was_active is False
    }

    students = User.objects.using(database).filter(role='student')
    reactivated_ids = list(students.select_for_update().filter(
        pk__in=originally_inactive, is_active=True,
    ).order_by('pk').values_list('pk', flat=True))
    students.filter(pk__in=reactivated_ids).update(is_active=False, updated_at=timezone.now())
    audit.bulk_create([
        AuditLog(
            action='status_change',
            entity_type='User',
            entity_id=user_id,
            description='Restablecimiento de la baja manual de la alumna',
            payload={
                'scope': 'restore_manual_student_deactivation',
                'reversed_activation_log_id': originally_inactive[user_id],
            },
        )
        for user_id in reactivated_ids
    ])

    access_only_ids = [user_id for user_id, (_, was_active) in original_activity.items() if was_active is True]
    access_only = students.filter(pk__in=access_only_ids, is_active=True).count()
    active = students.filter(is_active=True).count()
    inactive = students.filter(is_active=False).count()
    print(
        f'Eunoia: manual deactivations restored={len(reactivated_ids)} '
        f'access-only activations kept={access_only} active students={active} inactive students={inactive}',
        flush=True,
    )


class Migration(migrations.Migration):
    dependencies = [('scheduling', '0014_restore_student_access')]
    operations = [migrations.RunPython(restore_manual_deactivations, migrations.RunPython.noop)]
