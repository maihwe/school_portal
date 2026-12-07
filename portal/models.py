from decimal import Decimal
from itertools import count

from django.core.exceptions import ValidationError
from django.db import models, router
from django.contrib.auth.models import User
from django.core.validators import MaxValueValidator, MinValueValidator
from django.utils import timezone

CLASS_CHOICES = [
    ('JSS 1', 'JSS 1'), ('JSS 2', 'JSS 2'), ('JSS 3', 'JSS 3'),
    ('SS 1', 'SS 1'), ('SS 2', 'SS 2'), ('SS 3', 'SS 3'),
]

SUBJECT_CHOICES = [
    ('Junior Secondary (JSS)', [
        ('English Studies', 'English Studies'), ('Mathematics', 'Mathematics'),
        ('Basic Science', 'Basic Science'), ('Basic Technology', 'Basic Technology'),
        ('National Values Education', 'National Values Education'),
        ('Civic Education', 'Civic Education'), ('Social Studies', 'Social Studies'),
        ('Security Education', 'Security Education'),
        ('Cultural and Creative Arts', 'Cultural and Creative Arts'),
        ('Business Studies', 'Business Studies'),
        ('Pre-Vocational Studies', 'Pre-Vocational Studies'),
        ('Agricultural Science', 'Agricultural Science'), ('Home Economics', 'Home Economics'),
        ('Computer Studies / ICT', 'Computer Studies / ICT'),
        ('Physical and Health Education', 'Physical and Health Education'),
        ('Christian Religious Studies', 'Christian Religious Studies'),
        ('Islamic Studies', 'Islamic Studies'), ('French', 'French'),
        ('Arabic', 'Arabic'), ('Hausa', 'Hausa'), ('Igbo', 'Igbo'), ('Yoruba', 'Yoruba'),
    ]),
    ('Senior Secondary - Compulsory', [
        ('English Language', 'English Language'), ('General Mathematics', 'General Mathematics'),
        ('Civic Education', 'Civic Education'), ('Trade / Entrepreneurship', 'Trade / Entrepreneurship'),
    ]),
    ('Senior Secondary - Sciences', [
        ('Biology', 'Biology'), ('Chemistry', 'Chemistry'), ('Physics', 'Physics'),
        ('Further Mathematics', 'Further Mathematics'),
        ('Agricultural Science', 'Agricultural Science'),
        ('Health Education', 'Health Education'), ('Physical Education', 'Physical Education'),
        ('Computer Studies', 'Computer Studies'), ('Data Processing', 'Data Processing'),
        ('Food and Nutrition', 'Food and Nutrition'),
    ]),
    ('Senior Secondary - Humanities', [
        ('Literature in English', 'Literature in English'), ('Government', 'Government'),
        ('History', 'History'), ('Geography', 'Geography'),
        ('Christian Religious Studies', 'Christian Religious Studies'),
        ('Islamic Studies', 'Islamic Studies'), ('French', 'French'),
        ('Hausa', 'Hausa'), ('Igbo', 'Igbo'), ('Yoruba', 'Yoruba'),
        ('Visual Art', 'Visual Art'), ('Music', 'Music'),
    ]),
    ('Senior Secondary - Business', [
        ('Economics', 'Economics'), ('Commerce', 'Commerce'),
        ('Financial Accounting', 'Financial Accounting'),
        ('Office Practice', 'Office Practice'), ('Insurance', 'Insurance'),
        ('Store Management', 'Store Management'),
    ]),
    ('Senior Secondary - Trade / Vocational', [
        ('Marketing', 'Marketing'), ('Catering Craft Practice', 'Catering Craft Practice'),
        ('Garment Making', 'Garment Making'), ('Animal Husbandry', 'Animal Husbandry'),
        ('Fisheries', 'Fisheries'), ('Auto Mechanics', 'Auto Mechanics'),
        ('Electrical Installation', 'Electrical Installation'),
        ('Technical Drawing', 'Technical Drawing'), ('Woodwork', 'Woodwork'),
        ('Building Construction', 'Building Construction'),
    ]),
]

SESSION_CHOICES = [(f'{year}/{year + 1}', f'{year}/{year + 1}') for year in range(2010, 2041)]
TERM_CHOICES = [('First', 'First Term'), ('Second', 'Second Term'), ('Third', 'Third Term')]

# 1. Student Profile with Passport Photo and Pin Access
class StudentProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    middle_name = models.CharField(max_length=60, blank=True, verbose_name='Middle name')
    student_id = models.CharField(max_length=32, unique=True, editable=False, verbose_name='Admission number')
    current_class = models.CharField(max_length=20, choices=CLASS_CHOICES)
    passport_photo = models.ImageField(upload_to='passports/', blank=True, null=True)
    result_pin = models.CharField(max_length=12, help_text="12-digit Scratch Card PIN to view results", blank=True, null=True)
    date_of_birth = models.DateField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if self._state.adding and not self.student_id and self.user_id is not None:
            self.current_class = self.current_class or CLASS_CHOICES[0][0]
            class_code = self.current_class.replace(' ', '').upper()
            admission_year = timezone.localdate().year
            using = kwargs.get('using') or router.db_for_write(type(self), instance=self)
            profiles = StudentProfile.objects.using(using)
            other_users = User.objects.using(using).exclude(pk=self.user_id)
            for number in count(self.user_id):
                candidate = f'{class_code}/{number:04d}/{admission_year}'
                if (
                    profiles.filter(student_id__iexact=candidate).exists()
                    or other_users.filter(username__iexact=candidate).exists()
                ):
                    continue
                self.student_id = candidate
                break
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user.get_full_name()} ({self.student_id})"

# 2. Academic Results
class ExamResult(models.Model):
    student = models.ForeignKey(StudentProfile, on_delete=models.CASCADE)
    class_level = models.CharField(max_length=20, choices=CLASS_CHOICES, default='JSS 1')
    subject = models.CharField(max_length=60, choices=SUBJECT_CHOICES)
    continuous_assessment = models.IntegerField(
        blank=True, null=True, verbose_name='CA score (30)',
        help_text='Used when there are no CA activities. Leave blank while the mark is pending.',
        validators=[MinValueValidator(0), MaxValueValidator(30)],
    )
    exam_score = models.IntegerField(
        blank=True, null=True, verbose_name='Exam score (70)',
        help_text='Leave blank while the mark is pending.',
        validators=[MinValueValidator(0), MaxValueValidator(70)],
    )
    term = models.CharField(max_length=15, choices=TERM_CHOICES)
    session = models.CharField(max_length=15, choices=SESSION_CHOICES, default='2026/2027')

    @property
    def ca_score(self):
        activities = list(self.ca_activities.all()) if self.pk else []
        if not activities:
            return self.continuous_assessment
        if any(activity.points_earned is None for activity in activities):
            return None
        earned = sum(activity.points_earned for activity in activities)
        possible = sum(activity.points_possible for activity in activities)
        return (Decimal(30 * earned) / possible).quantize(Decimal('0.01'))

    @property
    def total_score(self):
        ca_score = self.ca_score
        if ca_score is not None and self.exam_score is not None:
            return ca_score + self.exam_score

    def __str__(self):
        return f"{self.student.student_id} - {self.subject} ({self.term} Term)"


class ContinuousAssessment(models.Model):
    class Kind(models.TextChoices):
        QUIZ = 'quiz', 'Quiz'
        CLASSWORK = 'classwork', 'Classwork'
        ASSIGNMENT = 'assignment', 'Assignment'
        PRACTICAL = 'practical', 'Practical'
        PROJECT = 'project', 'Project'
        TEST = 'test', 'CA test'
        OTHER = 'other', 'Other'

    result = models.ForeignKey(ExamResult, on_delete=models.CASCADE, related_name='ca_activities')
    title = models.CharField(max_length=100)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    points_possible = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    points_earned = models.PositiveSmallIntegerField(blank=True, null=True)

    class Meta:
        verbose_name_plural = 'continuous assessments'
        constraints = [
            models.CheckConstraint(
                condition=models.Q(points_possible__gt=0) & (
                    models.Q(points_earned__lte=models.F('points_possible')) | models.Q(points_earned__isnull=True)
                ),
                name='portal_ca_points_in_range',
            ),
        ]

    def clean(self):
        if self.points_earned is not None and self.points_possible is not None and self.points_earned > self.points_possible:
            raise ValidationError({'points_earned': 'Enter a mark within the available points.'})

    def __str__(self):
        return self.title


class PaymentMethod(models.TextChoices):
    CASH = 'cash', 'Cash'
    TRANSFER = 'transfer', 'Bank transfer'
    CARD = 'card', 'Card / POS'
    OTHER = 'other', 'Other'


# 3. Fees and Invoice Tracking
class SchoolFeeInvoice(models.Model):
    class Category(models.TextChoices):
        TUITION = 'tuition', 'Tuition'
        DEVELOPMENT = 'development', 'Development levy'
        EXAMS = 'exams', 'Exam and registration fees'
        MATERIALS = 'materials', 'Books and materials'
        UNIFORMS = 'uniforms', 'Uniforms'
        TRANSPORT = 'transport', 'Transport'
        BOARDING = 'boarding', 'Boarding and meals'
        ACTIVITIES = 'activities', 'Activities'
        OTHER = 'other', 'Other fees'

    student = models.ForeignKey(StudentProfile, on_delete=models.CASCADE)
    title = models.CharField(max_length=100, default="Term Tuition Fees")
    category = models.CharField(max_length=20, choices=Category.choices, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    due_date = models.DateField(blank=True, null=True)
    is_paid = models.BooleanField(default=False)
    payment_reference = models.CharField(max_length=100, blank=True, null=True)
    date_created = models.DateTimeField(auto_now_add=True)
    is_demo = models.BooleanField(default=False, editable=False)

    @property
    def has_demo_reference(self):
        return self.is_paid and (self.payment_reference or '').startswith('EPM-DEMO-')

    @property
    def received_amount(self):
        if hasattr(self, 'receipt_total'):
            receipts = self.receipt_total
        else:
            receipts = self.payments.aggregate(total=models.Sum('amount'))['total'] if self.pk else None
        if receipts is not None:
            return receipts
        if self.is_paid and not self.has_demo_reference:
            return max(self.amount, Decimal('0.00'))
        return Decimal('0.00')

    @property
    def balance_due(self):
        if self.is_demo and self.has_demo_reference:
            return Decimal('0.00')
        return max(self.amount - self.received_amount, Decimal('0.00'))

    def __str__(self):
        return f'{self.student.student_id} · {self.title}'


class FeePayment(models.Model):
    invoice = models.ForeignKey(SchoolFeeInvoice, on_delete=models.PROTECT, related_name='payments')
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    received_on = models.DateField(default=timezone.localdate)
    method = models.CharField(max_length=15, choices=PaymentMethod.choices)
    reference = models.CharField(max_length=100, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='portal_fee_payment_positive')]

    def clean(self):
        if self.invoice_id and (self.invoice.is_demo or (self.invoice.is_paid and not self.invoice.has_demo_reference)):
            raise ValidationError({'invoice': 'Choose a real invoice that has no legacy settlement.'})

    def __str__(self):
        return f'{self.amount} received on {self.received_on}'


class FinanceEntry(models.Model):
    class Kind(models.TextChoices):
        INCOME = 'income', 'Other income'
        EXPENSE = 'expense', 'Expense'

    class IncomeCategory(models.TextChoices):
        GRANTS = 'grants', 'Grants'
        DONATIONS = 'donations', 'Donations'
        FUNDRAISING = 'fundraising', 'Fundraising'
        RENTAL = 'rental', 'Facility rental'
        OTHER = 'other_income', 'Other income'

    class ExpenseCategory(models.TextChoices):
        PAYROLL = 'payroll', 'Payroll'
        UTILITIES = 'utilities', 'Utilities'
        MATERIALS = 'materials', 'Teaching materials'
        TECHNOLOGY = 'technology', 'Technology'
        FACILITIES = 'facilities', 'Facilities and maintenance'
        TRANSPORT = 'transport', 'Transport'
        MEALS = 'meals', 'Meals and boarding'
        TRAINING = 'training', 'Staff training'
        ACTIVITIES = 'activities', 'Student activities'
        OTHER = 'other_expense', 'Other expense'

    kind = models.CharField(max_length=10, choices=Kind.choices, help_text='Record student fee receipts under Fee payments.')
    category = models.CharField(max_length=20, choices=[
        ('Other income', IncomeCategory.choices), ('Expenses', ExpenseCategory.choices),
    ])
    description = models.CharField(max_length=150)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    posted_on = models.DateField(default=timezone.localdate)
    method = models.CharField(max_length=15, choices=PaymentMethod.choices)
    reference = models.CharField(max_length=100, blank=True)

    class Meta:
        verbose_name_plural = 'finance entries'
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='portal_finance_entry_positive'),
        ]

    def clean(self):
        categories = {self.Kind.INCOME: self.IncomeCategory.values, self.Kind.EXPENSE: self.ExpenseCategory.values}
        if self.kind in categories and self.category not in categories[self.kind]:
            raise ValidationError({'category': 'Choose a category that matches the entry type.'})

    def __str__(self):
        return self.description
