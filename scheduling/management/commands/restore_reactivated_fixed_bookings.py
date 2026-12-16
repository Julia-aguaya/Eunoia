from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from scheduling.fixed_booking_policy import decide_fixed_booking_history
from scheduling.models import AuditAction, AuditLog, Booking, BookingStatus, ClassSession, User


class Command(BaseCommand):
    help = 'Dry-run or restore explicitly approved fixed bookings cancelled by global deactivation.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--booking-id',
            action='append',
            required=True,
            type=int,
            metavar='ID',
            help='Cancelled booking ID approved for restoration. Repeat for each booking.',
        )
        parser.add_argument('--apply', action='store_true', help='Create replacements after validation.')

    def handle(self, *args, **options):
        booking_ids = options['booking_id']
        if any(booking_id <= 0 for booking_id in booking_ids):
            raise CommandError('--booking-id must be a positive integer.')
        if len(set(booking_ids)) != len(booking_ids):
            raise CommandError('Each --booking-id must be unique.')

        for booking_id in booking_ids:
            result = self._apply(booking_id) if options['apply'] else self._preview(booking_id)
            self.stdout.write(
                f"booking_id={booking_id} action={result['action']} detail={result['detail']}"
            )

    def _preview(self, booking_id):
        booking = Booking.objects.select_related('student', 'session', 'session__section').filter(pk=booking_id).first()
        if booking is None:
            return {'action': 'SKIP_NOT_FOUND', 'detail': 'La reserva no existe.'}
        detail = self._validate(
            booking=booking,
            student=booking.student,
            session=booking.session,
            history=list(Booking.objects.filter(session=booking.session, student=booking.student).order_by('pk')),
        )
        if detail is not None:
            return {'action': 'SKIP', 'detail': detail}
        return {'action': 'WOULD_CREATE', 'detail': 'Crearia una nueva reserva fija y conservaria el historial cancelado.'}

    def _apply(self, booking_id):
        with transaction.atomic():
            candidate = Booking.objects.filter(pk=booking_id).values('student_id', 'session_id').first()
            if candidate is None:
                return {'action': 'SKIP_NOT_FOUND', 'detail': 'La reserva no existe.'}

            student = User.objects.select_for_update().get(pk=candidate['student_id'])
            session = ClassSession.objects.select_for_update().select_related('section').get(pk=candidate['session_id'])
            history = list(
                Booking.objects.select_for_update().filter(session=session, student=student).order_by('pk')
            )
            booking = next((item for item in history if item.pk == booking_id), None)
            if booking is None:
                return {'action': 'SKIP_NOT_FOUND', 'detail': 'La reserva fue eliminada durante la operacion.'}

            detail = self._validate(booking=booking, student=student, session=session, history=history)
            if detail is not None:
                return {'action': 'SKIP', 'detail': detail}

            try:
                replacement = Booking.objects.create_booking(
                    session=session,
                    student=student,
                    allow_fixed_plan_history=True,
                )
            except ValidationError as exc:
                return {'action': 'SKIP', 'detail': self._validation_message(exc)}

            AuditLog.objects.create(
                action=AuditAction.CREATE,
                entity_type='Booking',
                entity_id=replacement.pk,
                description='Reserva fija restaurada tras una reactivacion global aprobada',
                payload={
                    'scope': 'restore_reactivated_fixed_bookings',
                    'replacement_booking_id': replacement.pk,
                    'historical_booking_id': booking.pk,
                    'student_id': student.pk,
                    'session_id': session.pk,
                },
            )
            return {
                'action': 'CREATED',
                'detail': f'Reserva fija #{replacement.pk} creada; el historial cancelado se conserva.',
            }

    @staticmethod
    def _validate(*, booking, student, session, history):
        decision = decide_fixed_booking_history(
            session=session,
            student=student,
            bookings=history,
            allow_global_deactivation_rebooking=True,
        )
        if decision.action != 'REBOOK_AFTER_GLOBAL_REACTIVATION':
            return decision.detail
        if not student.is_active:
            return 'La alumna sigue inactiva.'
        if session.status != 'scheduled':
            return 'La clase no esta programada.'
        if session.starts_at() <= timezone.now():
            return 'La clase ya comenzo o paso.'
        if not student.session_matches_effective_monthly_plan(session):
            return 'El plan vigente ya no incluye este horario fijo.'
        if Booking.objects.filter(session=session, status=BookingStatus.BOOKED).count() >= session.capacity:
            return 'La clase alcanzo su cupo.'
        return None

    @staticmethod
    def _validation_message(exc):
        messages = [message for items in exc.message_dict.values() for message in items]
        return ' '.join(messages)
