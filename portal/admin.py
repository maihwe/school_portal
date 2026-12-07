from datetime import date

from django import forms
from django.contrib import admin
from django.db.models import Sum
from django.urls import reverse
from django.utils.html import format_html

from .models import ContinuousAssessment, ExamResult, FeePayment, FinanceEntry, SchoolFeeInvoice, StudentProfile

admin.site.site_header = "Edor Peter's Memorial School"
admin.site.site_title = "EPM School Management"
admin.site.index_title = "School Management Portal"


class StudentProfileAdminForm(forms.ModelForm):
    class Meta:
        model = StudentProfile
        fields = '__all__'
        widgets = {
            'date_of_birth': forms.SelectDateWidget(
                years=range(date.today().year, 1949, -1)
            ),
        }


@admin.register(StudentProfile)
class StudentProfileAdmin(admin.ModelAdmin):
    form = StudentProfileAdminForm
    list_display = ('student_id', 'user', 'middle_name', 'current_class', 'date_of_birth')
    list_filter = ('current_class',)
    search_fields = ('student_id', 'user__username', 'user__first_name', 'user__last_name')
    readonly_fields = ('student_id',)
    date_hierarchy = 'date_of_birth'


class ContinuousAssessmentInline(admin.TabularInline):
    model = ContinuousAssessment
    extra = 0


@admin.register(ExamResult)
class ExamResultAdmin(admin.ModelAdmin):
    list_display = ('student', 'class_level', 'subject', 'term', 'session', 'ca_mark', 'exam_score', 'total_score')
    list_filter = ('class_level', 'term', 'session', 'subject')
    search_fields = ('student__student_id', 'student__user__first_name', 'student__user__last_name')
    ordering = ('-session', 'class_level', 'student', 'subject')
    list_select_related = ('student__user',)
    autocomplete_fields = ('student',)
    inlines = (ContinuousAssessmentInline,)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('ca_activities')

    @admin.display(description='CA score (30)', empty_value='Pending')
    def ca_mark(self, result):
        return result.ca_score


@admin.register(ContinuousAssessment)
class ContinuousAssessmentAdmin(admin.ModelAdmin):
    list_display = ('title', 'kind', 'result', 'points_earned', 'points_possible')
    list_filter = ('kind', 'result__class_level', 'result__session', 'result__term')
    search_fields = ('title', 'result__subject', 'result__student__student_id')
    autocomplete_fields = ('result',)
    list_select_related = ('result__student',)


@admin.register(SchoolFeeInvoice)
class SchoolFeeInvoiceAdmin(admin.ModelAdmin):
    list_display = ('student', 'title', 'category', 'amount', 'balance', 'due_date', 'is_demo')
    list_filter = ('category', 'student__current_class', 'due_date', 'is_demo')
    search_fields = ('title', 'student__student_id', 'student__user__first_name', 'student__user__last_name')
    list_select_related = ('student__user',)
    autocomplete_fields = ('student',)
    readonly_fields = ('balance', 'add_receipt', 'legacy_settlement', 'is_demo')
    exclude = ('is_paid', 'payment_reference')
    date_hierarchy = 'date_created'

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(receipt_total=Sum('payments__amount'))

    @admin.display(description='Balance due (NGN)')
    def balance(self, invoice):
        return invoice.balance_due if invoice else None

    @admin.display(description='Fee payments')
    def add_receipt(self, invoice):
        if invoice and invoice.pk and not invoice.is_demo and (not invoice.is_paid or invoice.has_demo_reference):
            return format_html('<a href="{}?invoice={}">Record a payment for this invoice</a>', reverse('admin:portal_feepayment_add'), invoice.pk)

    @admin.display(description='Legacy settlement')
    def legacy_settlement(self, invoice):
        if invoice and invoice.is_paid:
            label = 'Demo payment' if invoice.has_demo_reference else 'Marked paid before dated receipts'
            return f'{label} · {invoice.payment_reference}' if invoice.payment_reference else label


@admin.register(FeePayment)
class FeePaymentAdmin(admin.ModelAdmin):
    list_display = ('invoice', 'amount', 'received_on', 'method', 'reference')
    list_filter = ('method',)
    list_select_related = ('invoice__student',)
    search_fields = ('reference', 'invoice__title', 'invoice__student__student_id')
    autocomplete_fields = ('invoice',)
    date_hierarchy = 'received_on'


@admin.register(FinanceEntry)
class FinanceEntryAdmin(admin.ModelAdmin):
    list_display = ('description', 'kind', 'category', 'amount', 'posted_on', 'method')
    list_filter = ('kind', 'category', 'method')
    search_fields = ('description', 'reference')
    date_hierarchy = 'posted_on'
