from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import ContinuousAssessment, ExamResult, FeePayment, FinanceEntry, SchoolFeeInvoice


class SchoolAnalysisTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser(username='analysis.admin')
        cls.staff = users.create_user(username='analysis.staff', is_staff=True)
        cls.student = users.create_user(username='analysis.student').studentprofile
        cls.student.current_class = 'JSS 3'
        cls.student.result_pin = '123456789012'
        cls.student.save()

    def add_result(self, student=None, **fields):
        defaults = {
            'student': student or self.student, 'class_level': 'JSS 2', 'subject': 'Mathematics',
            'session': '2026/2027', 'term': 'First',
        }
        return ExamResult.objects.create(**(defaults | fields))

    def test_reports_are_private_to_school_administrators(self):
        url = reverse('admin_analysis')
        for user in [None, self.student.user, self.staff]:
            self.client.logout()
            if user:
                self.client.force_login(user)
            for tab in ['overview', 'assessments', 'finances']:
                with self.subTest(user=user, tab=tab):
                    response = self.client.get(url, {'tab': tab})
                    self.assertEqual(response.status_code, 302)
                    self.assertTrue(response.url.startswith(reverse('login')))

        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('admin_portal')), url)
        response = self.client.get(url)
        self.assertContains(response, 'Recommended actions')
        self.assertContains(response, 'Record the first assessment')
        self.assertIn('no-store', response.headers['Cache-Control'])

    def test_assessment_scopes_preserve_zero_marks_and_pending_components(self):
        zero = self.add_result(subject='English Studies', continuous_assessment=0, exam_score=0)
        self.add_result(term='Second', continuous_assessment=30, exam_score=70)
        result = self.add_result(continuous_assessment=30, exam_score=None)
        ContinuousAssessment.objects.create(
            result=result, title='Fractions quiz', kind='quiz', points_earned=5, points_possible=10,
        )
        project = ContinuousAssessment.objects.create(
            result=result, title='Measurement project', kind='project', points_possible=20,
        )
        self.assertIsNone(result.ca_score)
        self.assertEqual(zero.total_score, 0)
        project.points_earned = 15
        project.save(update_fields=['points_earned'])
        self.assertEqual(result.ca_score, Decimal('20.00'))
        self.assertIsNone(result.total_score)

        self.client.force_login(self.admin)
        response = self.client.get(reverse('admin_analysis'), {
            'tab': 'assessments', 'session': '2026/2027', 'term': 'First', 'class_level': 'JSS 2',
        })
        summary = response.context['assessments']['summary']
        self.assertEqual(summary['records'], 2)
        self.assertEqual(summary['ca_average'], Decimal('10.00'))
        self.assertEqual(summary['exam_average'], 0)
        self.assertEqual(summary['complete'], 1)
        self.assertContains(response, 'Check pending marks')
        self.assertContains(response, 'Project')
        self.assertEqual(self.client.get(response.context['assessments']['records_url']).status_code, 200)

        self.client.force_login(self.student.user)
        student_url = reverse('student_dashboard')
        self.assertNotContains(self.client.get(student_url), '20/30')
        response = self.client.post(student_url, {'verify_pin': '', 'result_pin': self.student.result_pin})
        self.assertContains(response, '20/30')
        self.assertContains(response, '0/70')
        self.assertContains(response, 'Pending')

    def test_admin_records_a_pending_exam_with_an_individual_ca(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('admin:portal_examresult_add'), {
            'student': self.student.pk, 'class_level': 'JSS 2', 'subject': 'Mathematics',
            'term': 'First', 'session': '2026/2027',
            'ca_activities-TOTAL_FORMS': '1', 'ca_activities-INITIAL_FORMS': '0',
            'ca_activities-0-title': 'Term quiz', 'ca_activities-0-kind': 'quiz',
            'ca_activities-0-points_possible': '20', 'ca_activities-0-points_earned': '15',
            '_save': 'Save',
        })
        self.assertRedirects(response, reverse('admin:portal_examresult_changelist'))
        result = ExamResult.objects.get(student=self.student)
        self.assertEqual(result.ca_score, Decimal('22.50'))
        self.assertIsNone(result.exam_score)

    def test_forecast_uses_only_comparable_earlier_terms(self):
        users = get_user_model().objects
        for points in range(8, 16):
            student = users.create_user(username=f'earlier.{points}').studentprofile
            self.add_result(student, continuous_assessment=points, exam_score=2 * points)
            self.add_result(student, term='Second', continuous_assessment=points, exam_score=70)
            self.add_result(student, term='Third', continuous_assessment=points, exam_score=70)
            self.add_result(student, subject='English Studies', continuous_assessment=points, exam_score=70)
        for index in range(3):
            student = users.create_user(username=f'pending.{index}').studentprofile
            self.add_result(student, term='Second', continuous_assessment=12)

        self.client.force_login(self.admin)
        url = reverse('admin_analysis')
        response = self.client.get(url, {'tab': 'assessments', 'term': 'Second'})
        forecasts = response.context['assessments']['forecasts']
        self.assertEqual(len(forecasts), 1)
        self.assertEqual(forecasts[0]['sample'], 8)
        self.assertEqual(forecasts[0]['waiting'], 3)
        self.assertAlmostEqual(forecasts[0]['exam_estimate'], 24)

        ExamResult.objects.filter(term='First', subject='Mathematics', continuous_assessment=8).delete()
        response = self.client.get(url, {'tab': 'assessments', 'term': 'Second'})
        self.assertEqual(response.context['assessments']['forecasts'], [])

    def test_finance_balances_and_cash_exclude_simulations_and_respect_dates(self):
        today = timezone.localdate()
        yesterday = today - timedelta(days=1)
        invoice = SchoolFeeInvoice.objects.create(student=self.student, amount='100.00', category='tuition', due_date=yesterday)
        FeePayment.objects.create(invoice=invoice, received_on=yesterday, method='cash', amount='30.00')
        FeePayment.objects.create(invoice=invoice, received_on=today, method='transfer', amount='15.00')
        SchoolFeeInvoice.objects.create(student=self.student, amount='200.00', is_paid=True)
        SchoolFeeInvoice.objects.create(student=self.student, amount='20.00', is_paid=True, payment_reference='EPM-DEMO-OLD')
        SchoolFeeInvoice.objects.create(student=self.student, amount='90.00', is_demo=True)
        credit = SchoolFeeInvoice.objects.create(student=self.student, amount='50.00', category='materials')
        FeePayment.objects.create(invoice=credit, received_on=today, method='cash', amount='60.00')
        FinanceEntry.objects.create(
            kind='income', category='grants', description='Supplies grant', amount='10.00', posted_on=today, method='cash',
        )
        FinanceEntry.objects.create(
            kind='expense', category='materials', description='Supplies', amount='140.00', posted_on=today, method='transfer',
        )

        self.client.force_login(self.admin)
        url = reverse('admin_analysis')
        response = self.client.get(url, {'tab': 'finances', 'date_from': today, 'date_to': today})
        report = response.context['finances']
        self.assertEqual(report['fees']['summary'], {
            'count': 4, 'billed': Decimal('370.00'), 'applied': Decimal('295.00'),
            'outstanding': Decimal('75.00'), 'overdue': Decimal('55.00'), 'credit': Decimal('10.00'),
        })
        self.assertEqual(report['fees']['legacy_paid'], Decimal('200.00'))
        self.assertEqual(report['fees']['legacy_demo_count'], 1)
        self.assertEqual(report['cash']['fees'], Decimal('75.00'))
        self.assertEqual(report['cash']['net'], Decimal('-55.00'))
        self.assertContains(response, 'Follow up on overdue school fees')
        self.assertContains(response, 'Review cash outflow')
        self.assertContains(response, 'Fees by current class')

        response = self.client.get(url, {'tab': 'finances', 'date_from': today, 'date_to': yesterday})
        self.assertContains(response, 'Choose an end date on or after the start date.')
        self.assertNotIn('finances', response.context)

    def test_demo_route_cannot_clear_real_fees_and_receipts_update_student_balance(self):
        live = SchoolFeeInvoice.objects.create(student=self.student, title='Tuition', amount='200.00')
        demo = SchoolFeeInvoice.objects.create(student=self.student, title='Sample invoice', amount='50.00', is_demo=True)
        self.client.force_login(self.admin)
        response = self.client.post(reverse('admin:portal_feepayment_add'), {
            'invoice': live.pk, 'amount': '80.00', 'method': 'transfer',
            'received_on': timezone.localdate().isoformat(), 'reference': 'BURSARY-80', '_save': 'Save',
        })
        self.assertRedirects(response, reverse('admin:portal_feepayment_changelist'))

        self.client.force_login(self.student.user)
        self.assertEqual(self.client.post(reverse('demo_payment', args=[live.pk])).status_code, 404)
        demo_url = reverse('demo_payment', args=[demo.pk])
        self.assertRedirects(self.client.post(demo_url), reverse('student_dashboard'))
        demo.refresh_from_db()
        self.assertTrue(demo.has_demo_reference)
        reference = demo.payment_reference
        self.client.post(demo_url)
        demo.refresh_from_db()
        self.assertEqual(demo.payment_reference, reference)
        response = self.client.get(reverse('student_dashboard'))
        self.assertEqual(response.context['total_unpaid'], Decimal('120.00'))
        self.assertContains(response, 'Demo paid')
