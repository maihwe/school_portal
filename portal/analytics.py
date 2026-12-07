from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from statistics import mean
from urllib.parse import urlencode

from django.db import transaction
from django.db.models import Sum
from django.urls import reverse

from .models import CLASS_CHOICES, TERM_CHOICES, ExamResult, FeePayment, FinanceEntry, SchoolFeeInvoice


REVIEW_MARK = 50
MIN_FORECAST_GROUP = 3
MIN_TRAINING_STUDENTS = 8
FORECAST_NEIGHBOURS = 5
ZERO = Decimal('0.00')
STUDENT_ACCOUNTS = {'student__user__is_staff': False, 'student__user__is_superuser': False}
TERM_ORDER = {term: index for index, (term, _) in enumerate(TERM_CHOICES)}
CLASS_ORDER = {level: index for index, (level, _) in enumerate(CLASS_CHOICES)}
RESULT_FILTERS = ('class_level', 'term', 'session', 'subject')


@dataclass(frozen=True)
class Mark:
    result: ExamResult
    ca: int | Decimal | None

    @property
    def exam(self):
        return self.result.exam_score


@dataclass(frozen=True)
class Action:
    title: str
    detail: str
    link: str
    label: str


def assessment_records_url(scope):
    params = {f'{field}__exact': scope[field] for field in RESULT_FILTERS if scope.get(field)}
    url = reverse('admin:portal_examresult_changelist')
    return f'{url}?{urlencode(params)}' if params else url


def _period(session, term):
    return session, TERM_ORDER.get(term, -1)


def _score_summary(marks):
    ca_scores = [mark.ca for mark in marks if mark.ca is not None]
    exam_scores = [mark.exam for mark in marks if mark.exam is not None]
    paired = [mark for mark in marks if mark.ca is not None and mark.exam is not None]
    totals = [mark.ca + mark.exam for mark in paired]
    return {
        'records': len(marks),
        'students': len({mark.result.student_id for mark in marks}),
        'complete': len(totals),
        'ca_count': len(ca_scores),
        'exam_count': len(exam_scores),
        'ca_average': mean(ca_scores) if ca_scores else None,
        'exam_average': mean(exam_scores) if exam_scores else None,
        'average': mean(totals) if totals else None,
        'at_benchmark': sum(total >= REVIEW_MARK for total in totals),
        'exam_gap': mean(float(mark.ca) * 100 / 30 - mark.exam * 100 / 70 for mark in paired) if paired else None,
    }


def _assessment_actions(summary, subjects, scope):
    records_url = assessment_records_url(scope)
    if not summary['records']:
        return [Action(
            'Record the first assessment',
            'Enter CA marks as activities are graded. You can add exam marks after marking is complete.',
            reverse('admin:portal_examresult_add'), 'Add a result',
        )]

    actions = []
    missing_ca = summary['records'] - summary['ca_count']
    missing_exams = summary['records'] - summary['exam_count']
    if missing_ca or missing_exams:
        actions.append(Action(
            'Check pending marks',
            f'{missing_ca} CA entries and {missing_exams} exam entries are pending. '
            'Ask teachers to post graded work and confirm which exams are still scheduled.',
            records_url, 'Review results',
        ))
    below = [row for row in subjects if row['complete'] > row['at_benchmark']]
    if below:
        row = max(below, key=lambda row: row['complete'] - row['at_benchmark'])
        group_url = assessment_records_url({**scope, 'class_level': row['class_level'], 'subject': row['subject']})
        actions.append(Action(
            f'Review {row["class_level"]} {row["subject"]} work',
            f'{row["complete"] - row["at_benchmark"]} of {row["complete"]} completed results are below '
            f'{REVIEW_MARK}/100. Have the teacher identify a common misconception and check it again after targeted practice.',
            group_url, 'Open subject results',
        ))
    gaps = [row for row in subjects if row['complete'] >= 3 and row['exam_gap'] >= 15]
    if gaps:
        row = max(gaps, key=lambda row: row['exam_gap'])
        group_url = assessment_records_url({**scope, 'class_level': row['class_level'], 'subject': row['subject']})
        actions.append(Action(
            f'Compare CA and exam work in {row["class_level"]} {row["subject"]}',
            f'The exam average was {row["exam_gap"]:.0f} percentage points lower across '
            f'{row["complete"]} paired results. Compare the skills tested and moderate a sample of marked work.',
            group_url, 'Open subject results',
        ))
    return actions


def _exam_forecasts(marks, results):
    waiting = defaultdict(dict)
    for mark in marks:
        if mark.ca is not None and mark.exam is None:
            result = mark.result
            cohort = result.class_level, result.subject, result.session, result.term
            waiting[cohort][result.student_id] = mark.ca
    waiting = {cohort: students for cohort, students in waiting.items() if len(students) >= MIN_FORECAST_GROUP}
    if not waiting:
        return []

    history = defaultdict(list)
    earlier_results = results.filter(
        exam_score__isnull=False,
        class_level__in={cohort[0] for cohort in waiting},
        subject__in={cohort[1] for cohort in waiting},
        session__lte=max(cohort[2] for cohort in waiting),
    ).prefetch_related('ca_activities')
    for result in sorted(earlier_results, key=lambda row: (_period(row.session, row.term), row.pk)):
        if result.term in TERM_ORDER and (ca := result.ca_score) is not None:
            history[result.class_level, result.subject].append(Mark(result, ca))

    forecasts = []
    for (class_level, subject, session, term), targets in waiting.items():
        if term not in TERM_ORDER:
            continue
        # Retain the most recent eligible pair per student and keep later terms out of training.
        training = {
            mark.result.student_id: mark
            for mark in history[class_level, subject]
            if _period(mark.result.session, mark.result.term) < _period(session, term)
        }
        if len(training) < MIN_TRAINING_STUDENTS or len({mark.ca for mark in training.values()}) < 3:
            continue

        def predict(ca):
            matches = sorted(training.values(), key=lambda mark: abs(mark.ca - ca))[:FORECAST_NEIGHBOURS]
            weights = [1 / (1 + float(abs(mark.ca - ca))) for mark in matches]
            return sum(mark.exam * weight for mark, weight in zip(matches, weights)) / sum(weights)

        forecasts.append({
            'class_level': class_level, 'subject': subject, 'session': session, 'term': term,
            'waiting': len(targets), 'sample': len(training), 'exam_estimate': mean(map(predict, targets.values())),
        })
    return sorted(forecasts, key=lambda row: (CLASS_ORDER.get(row['class_level'], 99), row['subject'], row['session'], row['term']))


def assessment_report(scope, *, include_forecasts=False):
    all_results = ExamResult.objects.filter(**STUDENT_ACCOUNTS)
    filters = {field: scope[field] for field in RESULT_FILTERS if scope.get(field)}
    results = all_results.filter(**filters).order_by('pk').prefetch_related('ca_activities')
    marks = [Mark(result, result.ca_score) for result in results]
    by_class, by_subject, by_period, by_activity = (defaultdict(list) for _ in range(4))
    for mark in marks:
        result = mark.result
        by_class[result.class_level].append(mark)
        by_subject[result.class_level, result.subject].append(mark)
        by_period[result.session, result.term].append(mark)
        for activity in result.ca_activities.all():
            by_activity[activity.get_kind_display()].append(activity)

    class_levels = [scope['class_level']] if scope.get('class_level') else list(CLASS_ORDER)
    class_levels.extend(level for level in by_class if level not in CLASS_ORDER and level not in class_levels)
    classes = [
        {'label': level or 'Class not recorded', **_score_summary(by_class[level])} for level in class_levels
    ]
    subjects = [
        {'class_level': level, 'subject': subject, **_score_summary(by_subject[level, subject])}
        for level, subject in sorted(by_subject, key=lambda pair: (CLASS_ORDER.get(pair[0], 99), pair[1]))
    ]
    periods = [
        {'session': session, 'term': term, **_score_summary(by_period[session, term])}
        for session, term in sorted(by_period, key=lambda pair: _period(*pair), reverse=True)
    ]
    activities = []
    for kind, entries in sorted(by_activity.items()):
        graded = [entry for entry in entries if entry.points_earned is not None]
        activities.append({
            'kind': kind, 'count': len(entries), 'graded': len(graded),
            'average': mean(entry.points_earned * 100 / entry.points_possible for entry in graded) if graded else None,
        })

    summary = _score_summary(marks)
    return {
        'summary': summary, 'classes': classes, 'subjects': subjects, 'periods': periods, 'activities': activities,
        'review_mark': REVIEW_MARK, 'training_minimum': MIN_TRAINING_STUDENTS,
        'forecast_group_minimum': MIN_FORECAST_GROUP,
        'forecasts': _exam_forecasts(marks, all_results) if include_forecasts else [],
        'actions': _assessment_actions(summary, subjects, scope),
        'records_url': assessment_records_url(scope),
    }


def _invoice_totals():
    return {'count': 0, 'billed': ZERO, 'applied': ZERO, 'outstanding': ZERO, 'overdue': ZERO, 'credit': ZERO}


def _invoice_report(invoices, today):
    total = _invoice_totals()
    by_class = defaultdict(_invoice_totals)
    by_category = defaultdict(_invoice_totals)
    overdue_count = undated_count = uncategorized_count = legacy_demo_count = 0
    legacy_paid = ZERO
    balances = invoices.select_related('student').annotate(receipt_total=Sum('payments__amount'))
    for invoice in balances.iterator():
        billed = max(invoice.amount, ZERO)
        received = invoice.received_amount
        due = invoice.balance_due
        overdue = bool(due and invoice.due_date and invoice.due_date < today)
        overdue_count += overdue
        undated_count += bool(due and not invoice.due_date)
        uncategorized_count += not invoice.category
        legacy_demo_count += invoice.has_demo_reference
        if invoice.is_paid and not invoice.has_demo_reference and invoice.receipt_total is None:
            legacy_paid += received

        category = invoice.get_category_display() or 'Uncategorized'
        for group in (total, by_class[invoice.student.current_class], by_category[category]):
            group['count'] += 1
            group['billed'] += billed
            group['applied'] += min(received, billed)
            group['outstanding'] += due
            group['overdue'] += due if overdue else ZERO
            group['credit'] += max(received - invoice.amount, ZERO)

    return {
        'summary': total, 'overdue_count': overdue_count, 'undated_count': undated_count,
        'legacy_paid': legacy_paid, 'legacy_demo_count': legacy_demo_count, 'uncategorized_count': uncategorized_count,
        'classes': [{'label': level or 'Class not recorded', **values} for level, values in sorted(
            by_class.items(), key=lambda item: (CLASS_ORDER.get(item[0], 99), item[0]),
        )],
        'categories': [{'label': category, **values} for category, values in sorted(by_category.items())],
    }


def _filter_dates(queryset, field, date_from, date_to):
    if date_from:
        queryset = queryset.filter(**{f'{field}__gte': date_from})
    if date_to:
        queryset = queryset.filter(**{f'{field}__lte': date_to})
    return queryset


def _cash_report(invoices, date_from, date_to):
    receipts = _filter_dates(FeePayment.objects.filter(invoice__in=invoices), 'received_on', date_from, date_to)
    entries = _filter_dates(FinanceEntry.objects.all(), 'posted_on', date_from, date_to)
    cash = {'fees': ZERO, 'income': ZERO, 'expenses': ZERO}
    by_month = defaultdict(lambda: {'fees': ZERO, 'income': ZERO, 'expenses': ZERO})
    income_categories, expense_categories, receipt_methods = (defaultdict(lambda: ZERO) for _ in range(3))
    for receipt in receipts.only('received_on', 'amount', 'method').iterator():
        cash['fees'] += receipt.amount
        by_month[receipt.received_on.replace(day=1)]['fees'] += receipt.amount
        receipt_methods[receipt.get_method_display()] += receipt.amount
    for entry in entries.only('posted_on', 'amount', 'kind', 'category').iterator():
        if entry.kind == FinanceEntry.Kind.INCOME:
            bucket, categories = 'income', income_categories
        else:
            bucket, categories = 'expenses', expense_categories
        cash[bucket] += entry.amount
        by_month[entry.posted_on.replace(day=1)][bucket] += entry.amount
        categories[entry.get_category_display()] += entry.amount

    def net(amounts):
        return amounts['fees'] + amounts['income'] - amounts['expenses']

    return {
        **cash, 'net': net(cash),
        'months': [
            {'month': month, **amounts, 'net': net(amounts)} for month, amounts in sorted(by_month.items(), reverse=True)
        ],
        'income_categories': sorted(income_categories.items(), key=lambda item: (-item[1], item[0])),
        'expense_categories': sorted(expense_categories.items(), key=lambda item: (-item[1], item[0])),
        'receipt_methods': sorted(receipt_methods.items()),
    }


def _finance_actions(fees, cash):
    actions = []
    invoices = reverse('admin:portal_schoolfeeinvoice_changelist')
    if fees['overdue_count']:
        actions.append(Action(
            'Follow up on overdue school fees',
            f'₦{fees["summary"]["overdue"]:,.2f} is overdue across {fees["overdue_count"]} invoices. '
            'Confirm the balances before agreeing payment dates with families.',
            invoices, 'Review invoices',
        ))
    if cash['net'] < ZERO:
        actions.append(Action(
            'Review cash outflow',
            f'Recorded spending exceeds recorded receipts and other income by ₦{-cash["net"]:,.2f}. '
            'Reconcile entries against the bank and cash records before committing new spending.',
            reverse('admin:portal_financeentry_changelist'), 'Review finance entries',
        ))
    if fees['undated_count'] or fees['uncategorized_count']:
        actions.append(Action(
            'Complete invoice details',
            f'{fees["undated_count"]} open invoices lack a due date and {fees["uncategorized_count"]} '
            'invoices lack a category. Fill these in to improve follow-up and fee reporting.',
            invoices, 'Update invoices',
        ))
    if fees['summary']['credit']:
        actions.append(Action(
            'Reconcile fee credits',
            f'Fee records show ₦{fees["summary"]["credit"]:,.2f} in credits. '
            'Check the invoices and receipts and confirm how each credit should be applied.',
            invoices, 'Review invoices',
        ))
    if not fees['summary']['count'] and not cash['months']:
        actions.append(Action(
            'Start tracking school finances',
            'Add fee invoices and record payments as they arrive. Enter other income and school spending as finance entries.',
            reverse('admin:portal_schoolfeeinvoice_add'), 'Add a fee invoice',
        ))
    return actions


@transaction.atomic
def finance_report(today, *, date_from=None, date_to=None):
    invoices = SchoolFeeInvoice.objects.filter(**STUDENT_ACCOUNTS)
    live_invoices = invoices.filter(is_demo=False)
    fees = _invoice_report(live_invoices, today)
    cash = _cash_report(live_invoices, date_from, date_to)
    return {
        'fees': fees, 'cash': cash, 'demo_count': invoices.filter(is_demo=True).count(),
        'actions': _finance_actions(fees, cash),
    }
