from django.contrib.auth.models import User
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import StudentProfile


def create_student_profile(user):
    """Return the student's profile, creating it when their account needs one."""
    if user.is_staff or user.is_superuser:
        return
    profile, _ = StudentProfile.objects.using(user._state.db).get_or_create(
        user=user, defaults={'current_class': getattr(user, '_admission_class', '')},
    )
    return profile


@receiver(post_save, sender=User)
def create_student_profile_for_new_user(sender, instance, created, **kwargs):
    if created and not kwargs.get('raw'):
        create_student_profile(instance)
