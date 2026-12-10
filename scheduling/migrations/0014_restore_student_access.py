from django.db import migrations
from django.utils import timezone


def restore_student_access(apps, schema_editor):
    User = apps.get_model('scheduling', 'User')
    MonthlyAccessStatus = apps.get_model('scheduling', 'MonthlyAccessStatus')
    AuditLog = apps.get_model('scheduling', 'AuditLog')
    database = schema_editor.connection.alias
    now = timezone.now()
    month = timezone.localdate(now).replace(day=1)
    students = list(User.objects.using(database).select_for_update().filter(role='student').order_by('pk'))
    accesses = MonthlyAccessStatus.objects.using(database)
    changes = []

    for student in students:
        access = accesses.select_for_update().filter(
            student_id=student.pk,
            month__lte=month,
        ).order_by('-month').first()
        has_access = access is not None and access.status == 'active' and access.booking_enabled
        if student.is_active and has_access:
            continue

        if not has_access:
            if access is not None and access.month == month:
                accesses.filter(pk=access.pk).update(
                    status='active', booking_enabled=True, deactivated_at=None, updated_at=now,
                )
            else:
                accesses.create(student_id=student.pk, month=month, status='active', booking_enabled=True)

        if not student.is_active:
            User.objects.using(database).filter(pk=student.pk).update(is_active=True, updated_at=now)

        changes.append(AuditLog(
            action='status_change',
            entity_type='User',
            entity_id=student.pk,
            description='Activación de acceso en el restablecimiento de alumnas',
            payload={
                'scope': 'student_access_restore',
                'month': month.isoformat(),
                'previous_login_active': student.is_active,
                'previous_access_status': access.status if access else None,
            },
        ))

    AuditLog.objects.using(database).bulk_create(changes)
    print(f'Eunoia: student accounts checked={len(students)} access restored={len(changes)}', flush=True)


class Migration(migrations.Migration):
    dependencies = [('scheduling', '0013_passwordresetratelimit')]
    operations = [migrations.RunPython(restore_student_access, migrations.RunPython.noop)]
