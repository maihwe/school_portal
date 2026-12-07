from uuid import uuid4

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.utils import timezone

from .models import CLASS_CHOICES, SESSION_CHOICES, TERM_CHOICES, StudentProfile


class PortalAuthenticationForm(AuthenticationForm):
    """Accept a student's admission number as well as their existing username."""

    def clean(self):
        identifier = self.cleaned_data.get('username')
        # Keep existing usernames authoritative if an admission number overlaps.
        if identifier and not get_user_model().objects.filter(username=identifier).exists():
            try:
                student = StudentProfile.objects.select_related('user').get(
                    student_id__iexact=identifier,
                    user__is_staff=False,
                    user__is_superuser=False,
                )
            except (StudentProfile.DoesNotExist, StudentProfile.MultipleObjectsReturned):
                pass
            else:
                self.cleaned_data['username'] = student.user.get_username()
        return super().clean()


class AssessmentFilters(forms.Form):
    session = forms.ChoiceField(required=False, choices=[('', 'All sessions'), *reversed(SESSION_CHOICES)])
    term = forms.ChoiceField(required=False, choices=[('', 'All terms'), *TERM_CHOICES])
    class_level = forms.ChoiceField(label='Class', required=False, choices=[('', 'All classes'), *CLASS_CHOICES])


class CashActivityFilters(forms.Form):
    date_from = forms.DateField(label='From', required=False, widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))
    date_to = forms.DateField(label='To', required=False, widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))

    def clean(self):
        cleaned = super().clean()
        date_from, date_to = cleaned.get('date_from'), cleaned.get('date_to')
        if date_from and date_to and date_from > date_to:
            self.add_error('date_to', 'Choose an end date on or after the start date.')
        return cleaned


class StudentPassportWidget(forms.ClearableFileInput):
    template_name = 'portal/widgets/passport_photo.html'


class StudentDetailsForm(forms.ModelForm):
    first_name = forms.CharField(label='First name', max_length=150)
    last_name = forms.CharField(label='Surname', max_length=150)
    email = forms.EmailField(label='Email address', required=False)
    result_pin = forms.RegexField(
        r'^[0-9]{12}$', label='Result-checker PIN', required=False,
        help_text='Optional. Enter the 12 digits from the student’s result card.',
        error_messages={'invalid': 'Enter exactly 12 digits, or leave this blank.'},
        widget=forms.TextInput(attrs={'inputmode': 'numeric', 'maxlength': 12}),
    )
    login_password = forms.CharField(
        label='Login password', strip=False,
        help_text='Use at least 8 characters. Avoid names and common passwords.',
        widget=forms.PasswordInput(attrs={'autocomplete': 'new-password', 'id': 'id_password'}),
    )

    class Meta:
        model = StudentProfile
        fields = (
            'first_name', 'middle_name', 'last_name', 'date_of_birth',
            'current_class', 'email', 'passport_photo', 'result_pin', 'login_password',
        )
        labels = {'current_class': 'Class'}
        help_texts = {
            'passport_photo': 'Optional. Upload a clear passport photograph.',
        }
        widgets = {
            'date_of_birth': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
            'passport_photo': StudentPassportWidget(attrs={'accept': 'image/*'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            user = self.instance.user
            for name in ('first_name', 'last_name', 'email'):
                self.initial[name] = getattr(user, name)
            self.fields['login_password'].required = False
            self.fields['login_password'].label = 'New login password'
            self.fields['login_password'].help_text = 'Leave blank to keep the current password. Enter a new password to reset it.'

    def clean_date_of_birth(self):
        date_of_birth = self.cleaned_data.get('date_of_birth')
        if date_of_birth and date_of_birth > timezone.localdate():
            raise forms.ValidationError('Date of birth must be today or earlier.')
        return date_of_birth

    def clean_login_password(self):
        password = self.cleaned_data.get('login_password')
        if password:
            user = get_user_model()(
                username=self.instance.user.username if self.instance.pk else '',
                first_name=self.cleaned_data.get('first_name', ''),
                last_name=self.cleaned_data.get('last_name', ''),
                email=self.cleaned_data.get('email', ''),
            )
            validate_password(password, user)
        return password

    @transaction.atomic
    def save(self):
        if self.instance.pk:
            student = self.instance
            user = student.user
        else:
            user = get_user_model()(username=f'student.{uuid4().hex}')
            # The account's post-save signal uses the selected class when it creates the profile.
            user._admission_class = self.cleaned_data['current_class']
            student = None
        for name in ('first_name', 'last_name', 'email'):
            setattr(user, name, self.cleaned_data[name])
        if self.cleaned_data.get('login_password'):
            user.set_password(self.cleaned_data['login_password'])
        user.save()
        # Account creation already creates a profile through the existing signal.
        if student is None:
            student = user.studentprofile
        for name in ('middle_name', 'date_of_birth', 'current_class', 'result_pin'):
            setattr(student, name, self.cleaned_data[name])
        photo = self.cleaned_data.get('passport_photo')
        if photo is False:
            student.passport_photo = None
        elif photo:
            student.passport_photo = photo
        student.save()
        self.instance = student
        return student
