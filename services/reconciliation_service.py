"""Plan billing, earned-value forecasts, and collections reconciliation."""
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from models.customer import Customer
from models.payment import Payment
from models.plan import Plan


FORECAST_MONTHS = 12
FREQUENCY_MONTHS = {
    'monthly': 1,
    'quarterly': 3,
    'half yearly': 6,
    'annual': 12,
    'yearly': 12,
}


def _cycle_step(customer, plans_by_name):
    """Return the plan's cycle length using the same day cadence as billing."""
    plan = plans_by_name.get(customer.plan_name)
    if plan and plan.is_active and plan.validity_in_days:
        return ('days', max(int(plan.validity_in_days), 1))

    months = FREQUENCY_MONTHS.get((customer.payment_freq or '').strip().lower())
    if not months:
        months = max(int(customer.plan_duration_months or 1), 1)
    return ('months', months)


def _next_cycle_date(value, step):
    kind, count = step
    return value + timedelta(days=count) if kind == 'days' else value + relativedelta(months=count)


def _money(value):
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _month_range(first_month):
    return [first_month + relativedelta(months=index) for index in range(FORECAST_MONTHS)]


def build_reconciliation(first_month=None, today=None):
    """Build a 12-month schedule and the invoice/collection views for the page.

    Billing forecasts repeat the current full plan price on the customer's cycle.
    Earned plan value spreads that price over its term and assumes active customers
    continue their plans through the selected forecast window.
    """
    today = today or date.today()
    if not first_month:
        first_month = today.replace(day=1)
    else:
        first_month = first_month.replace(day=1)

    month_starts = _month_range(first_month)
    selected_month_end = first_month + relativedelta(months=1) - timedelta(days=1)
    month_end = month_starts[-1] + relativedelta(months=1) - timedelta(days=1)
    month_totals = {
        month: {'billing': 0.0, 'earned': 0.0, 'received': 0.0, 'deposits_billed': 0.0}
        for month in month_starts
    }
    plans_by_name = {plan.plan_name: plan for plan in Plan.query.all()}
    customers = (
        Customer.query
        .filter(Customer.customer_status == 'Active')
        .order_by(Customer.cust_name.asc())
        .all()
    )

    due_schedule = []
    overdue_amount = 0.0
    for customer in customers:
        plan_price = _money(customer.monthly_rent)
        term_months = max(int(customer.plan_duration_months or 1), 1)
        monthly_earned = round(plan_price / term_months, 2)
        for month in month_starts:
            month_totals[month]['earned'] += monthly_earned

        due_date = customer.next_billing_date or customer.plan_end_date
        if due_date:
            if due_date < today:
                overdue_amount += plan_price

            step = _cycle_step(customer, plans_by_name)
            forecast_due = due_date
            # The stored date is the next unpaid/renewal date. If it is stale,
            # preserve the overdue item above and move later projections forward.
            attempts = 0
            while forecast_due < first_month and attempts < 1200:
                forecast_due = _next_cycle_date(forecast_due, step)
                attempts += 1
            while forecast_due <= month_end:
                month_key = forecast_due.replace(day=1)
                if month_key in month_totals:
                    month_totals[month_key]['billing'] += plan_price
                forecast_due = _next_cycle_date(forecast_due, step)

        due_status = 'No billing date'
        if due_date:
            if due_date < today:
                due_status = 'Overdue'
            elif due_date <= today + timedelta(days=30):
                due_status = 'Due soon'
            else:
                due_status = 'Upcoming'
        due_schedule.append({
            'customer': customer,
            'due_date': due_date,
            'status': due_status,
            'plan_price': plan_price,
            'monthly_earned': monthly_earned,
        })

    due_schedule.sort(key=lambda row: (row['due_date'] is None, row['due_date'] or date.max, row['customer'].cust_name.lower()))
    selected_month_schedule = [
        row for row in due_schedule
        if row['due_date'] is not None
        and first_month <= row['due_date'] <= selected_month_end
    ]

    start_month_customers = (
        Customer.query
        .filter(Customer.plan_start_date >= first_month, Customer.plan_start_date <= selected_month_end)
        .order_by(Customer.plan_start_date.asc(), Customer.cust_name.asc())
        .all()
    )
    start_month_schedule = []
    for customer in start_month_customers:
        plan_price = _money(customer.monthly_rent)
        term_months = max(int(customer.plan_duration_months or 1), 1)
        start_month_schedule.append({
            'customer': customer,
            'plan_price': plan_price,
            'monthly_earned': round(plan_price / term_months, 2),
        })

    payments = (
        Payment.query
        .filter(Payment.payment_date >= first_month, Payment.payment_date <= month_end)
        .all()
    )
    customer_receipts = {}
    customer_deposits_billed = {}
    for payment in payments:
        month_key = payment.payment_date.replace(day=1)
        if month_key in month_totals:
            amount_paid = _money(payment.amount_paid)
            deposit_billed = _money(payment.deposit_amount)
            month_totals[month_key]['received'] += amount_paid
            month_totals[month_key]['deposits_billed'] += deposit_billed
            customer_receipts[payment.customer_id] = customer_receipts.get(payment.customer_id, 0.0) + amount_paid
            customer_deposits_billed[payment.customer_id] = customer_deposits_billed.get(payment.customer_id, 0.0) + deposit_billed

    for values in month_totals.values():
        for key in values:
            values[key] = round(values[key], 2)

    forecast = [{
        'month': month,
        **month_totals[month],
    } for month in month_starts]

    open_invoices = (
        Payment.query
        .options(joinedload(Payment.customer))
        .filter(Payment.amount_due > Payment.amount_paid)
        .order_by(Payment.payment_date.asc(), Payment.payment_id.asc())
        .all()
    )
    for invoice in open_invoices:
        invoice.reconciliation_balance = round(max(_money(invoice.amount_due) - _money(invoice.amount_paid), 0.0), 2)
    open_invoice_balance = round(sum(invoice.reconciliation_balance for invoice in open_invoices), 2)
    customer_open_balances = {}
    for invoice in open_invoices:
        if invoice.customer_id:
            customer_open_balances[invoice.customer_id] = (
                customer_open_balances.get(invoice.customer_id, 0.0) + invoice.reconciliation_balance
            )

    last_payment_rows = (
        Payment.query.with_entities(Payment.customer_id, func.max(Payment.payment_date))
        .group_by(Payment.customer_id)
        .all()
    )
    last_payment_by_customer = {customer_id: last_date for customer_id, last_date in last_payment_rows}

    selected_month_totals = {
        'plan_price': round(sum(row['plan_price'] for row in selected_month_schedule), 2),
        'monthly_earned': round(sum(row['monthly_earned'] for row in selected_month_schedule), 2),
        'receipts': round(sum(customer_receipts.get(row['customer'].cust_id, 0.0) for row in selected_month_schedule), 2),
        'deposits_billed': round(sum(customer_deposits_billed.get(row['customer'].cust_id, 0.0) for row in selected_month_schedule), 2),
        'open_balance': round(sum(customer_open_balances.get(row['customer'].cust_id, 0.0) for row in selected_month_schedule), 2),
    }
    start_month_totals = {
        'plan_price': round(sum(row['plan_price'] for row in start_month_schedule), 2),
        'monthly_earned': round(sum(row['monthly_earned'] for row in start_month_schedule), 2),
        'receipts': round(sum(customer_receipts.get(row['customer'].cust_id, 0.0) for row in start_month_schedule), 2),
        'deposits_billed': round(sum(customer_deposits_billed.get(row['customer'].cust_id, 0.0) for row in start_month_schedule), 2),
        'open_balance': round(sum(customer_open_balances.get(row['customer'].cust_id, 0.0) for row in start_month_schedule), 2),
    }

    return {
        'forecast': forecast,
        'customers': customers,
        'due_schedule': due_schedule,
        'selected_month_schedule': selected_month_schedule,
        'selected_month_totals': selected_month_totals,
        'start_month_schedule': start_month_schedule,
        'start_month_totals': start_month_totals,
        'open_invoices': open_invoices,
        'open_invoice_balance': open_invoice_balance,
        'overdue_amount': round(overdue_amount, 2),
        'overdue_count': sum(1 for row in due_schedule if row['status'] == 'Overdue'),
        'forecast_billing_total': round(sum(row['billing'] for row in forecast), 2),
        'forecast_earned_total': round(sum(row['earned'] for row in forecast), 2),
        'last_payment_by_customer': last_payment_by_customer,
        'customer_receipts': {key: round(value, 2) for key, value in customer_receipts.items()},
        'customer_deposits_billed': {key: round(value, 2) for key, value in customer_deposits_billed.items()},
        'customer_open_balances': {key: round(value, 2) for key, value in customer_open_balances.items()},
        'first_month': first_month,
        'month_end': month_end,
        'today': today,
}
