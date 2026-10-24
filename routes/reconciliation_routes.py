"""Plan revenue reconciliation and forecast views."""
import csv
import io
from datetime import date

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from services.reconciliation_service import build_reconciliation


reconciliation_bp = Blueprint('reconciliation', __name__, url_prefix='/reconciliation')


def _first_month(value):
    try:
        return date.fromisoformat(f'{value}-01')
    except (TypeError, ValueError):
        return date.today().replace(day=1)


def _require_accounting_permission():
    if current_user.has_permission('accounting'):
        return None
    flash('Access denied.', 'danger')
    return redirect(url_for('dashboard.index'))


@reconciliation_bp.route('/')
@login_required
def index():
    denied = _require_accounting_permission()
    if denied:
        return denied

    month_filter = request.args.get('month', '').strip()
    data = build_reconciliation(_first_month(month_filter) if month_filter else None)
    return render_template(
        'reconciliation/index.html',
        **data,
        month_filter=data['first_month'].strftime('%Y-%m'),
        active_page='reconciliation',
    )


@reconciliation_bp.route('/export.csv')
@login_required
def export_csv():
    denied = _require_accounting_permission()
    if denied:
        return denied

    month_filter = request.args.get('month', '').strip()
    data = build_reconciliation(_first_month(month_filter) if month_filter else None)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Month', 'Expected plan billings', 'Earned plan value', 'Collections received (gross)', 'Deposits billed'])
    for row in data['forecast']:
        writer.writerow([
            row['month'].strftime('%Y-%m'),
            f"{row['billing']:.2f}",
            f"{row['earned']:.2f}",
            f"{row['received']:.2f}",
            f"{row['deposits_billed']:.2f}",
        ])
    writer.writerow([])
    writer.writerow([f"Customer billing schedule for {data['first_month'].strftime('%B %Y')}"])
    writer.writerow([
        'Customer', 'Plan', 'Payment cycle', 'Plan price', 'Earned plan value per month',
        'Collections received in window', 'Deposits billed in window',
        'Open invoice balance', 'Next billing date', 'Last payment date', 'Billing status',
    ])
    for row in data['selected_month_schedule']:
        customer = row['customer']
        last_payment = data['last_payment_by_customer'].get(customer.cust_id)
        writer.writerow([
            customer.cust_name,
            customer.plan_name,
            customer.payment_freq or '',
            f"{row['plan_price']:.2f}",
            f"{row['monthly_earned']:.2f}",
            f"{data['customer_receipts'].get(customer.cust_id, 0):.2f}",
            f"{data['customer_deposits_billed'].get(customer.cust_id, 0):.2f}",
            f"{data['customer_open_balances'].get(customer.cust_id, 0):.2f}",
            row['due_date'].isoformat() if row['due_date'] else '',
            last_payment.isoformat() if last_payment else '',
            row['status'],
        ])
    totals = data['selected_month_totals']
    writer.writerow([
        'Selected month totals', '', '',
        f"{totals['plan_price']:.2f}",
        f"{totals['monthly_earned']:.2f}",
        f"{totals['receipts']:.2f}",
        f"{totals['deposits_billed']:.2f}",
        f"{totals['open_balance']:.2f}",
        '', '', '',
    ])
    writer.writerow([])
    writer.writerow([f"Customers with plan start date in {data['first_month'].strftime('%B %Y')}"])
    writer.writerow([
        'Customer', 'Plan', 'Plan start date', 'Plan price', 'Earned plan value per month',
        'Collections received in window', 'Deposits billed in window',
        'Open invoice balance', 'Customer status',
    ])
    for row in data['start_month_schedule']:
        customer = row['customer']
        writer.writerow([
            customer.cust_name,
            customer.plan_name,
            customer.plan_start_date.isoformat(),
            f"{row['plan_price']:.2f}",
            f"{row['monthly_earned']:.2f}",
            f"{data['customer_receipts'].get(customer.cust_id, 0):.2f}",
            f"{data['customer_deposits_billed'].get(customer.cust_id, 0):.2f}",
            f"{data['customer_open_balances'].get(customer.cust_id, 0):.2f}",
            customer.customer_status,
        ])
    totals = data['start_month_totals']
    writer.writerow([
        'Selected month totals', '', '',
        f"{totals['plan_price']:.2f}",
        f"{totals['monthly_earned']:.2f}",
        f"{totals['receipts']:.2f}",
        f"{totals['deposits_billed']:.2f}",
        f"{totals['open_balance']:.2f}",
        '',
    ])
    writer.writerow([])
    writer.writerow(['Open invoices'])
    writer.writerow(['Invoice', 'Customer', 'Invoice date', 'Amount due', 'Amount paid', 'Balance', 'Deposit billed'])
    for invoice in data['open_invoices']:
        writer.writerow([
            invoice.invoice_no,
            invoice.customer.cust_name if invoice.customer else '',
            invoice.payment_date.isoformat(),
            f"{float(invoice.amount_due or 0):.2f}",
            f"{float(invoice.amount_paid or 0):.2f}",
            f"{invoice.reconciliation_balance:.2f}",
            f"{float(invoice.deposit_amount or 0):.2f}",
        ])

    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': 'attachment; filename=reconciliation_forecast.csv'},
    )
