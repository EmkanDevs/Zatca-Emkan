import frappe
import ksa_compliance.standard_doctypes.sales_invoice as ksa_sales_invoice
from erpnext.accounts.doctype.pos_invoice.pos_invoice import POSInvoice
from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice
from ksa_compliance import logger
from ksa_compliance.ksa_compliance.doctype.sales_invoice_additional_fields.sales_invoice_additional_fields import (
    SalesInvoiceAdditionalFields,
)
from ksa_compliance.ksa_compliance.doctype.zatca_business_settings.zatca_business_settings import ZATCABusinessSettings
from ksa_compliance.ksa_compliance.doctype.zatca_egs.zatca_egs import ZATCAEGS
from ksa_compliance.ksa_compliance.doctype.zatca_precomputed_invoice.zatca_precomputed_invoice import (
    ZATCAPrecomputedInvoice,
)
from ksa_compliance.standard_doctypes.sales_invoice import _should_enable_zatca_for_invoice, _submit_additional_fields


def apply_patches(*args, **kwargs):
    """Point ksa_compliance's on_submit handler at our version. Idempotent; safe to call on every
    request and job (before_request / before_job hooks pass keyword arguments, which are ignored)."""
    if ksa_sales_invoice.create_sales_invoice_additional_fields_doctype is not create_sales_invoice_additional_fields_doctype:
        ksa_sales_invoice.create_sales_invoice_additional_fields_doctype = create_sales_invoice_additional_fields_doctype


def create_sales_invoice_additional_fields_doctype(self: SalesInvoice | POSInvoice, method):
    """Copy of ksa_compliance 0.61.4 (version-16) create_sales_invoice_additional_fields_doctype,
    plus: no ZATCA record and no submission for customers with "dont_send_to_zatca" set."""
    if self.doctype == 'Sales Invoice' and not _should_enable_zatca_for_invoice(self.name):
        logger.info(f"Skipping additional fields for {self.name} because it's before start date")
        return

    settings = ZATCABusinessSettings.for_invoice(self.name, self.doctype)
    if not settings:
        if ZATCABusinessSettings.is_revoked_for_company(self.company):
            logger.info(f'Skipping additional fields for {self.name} because of revoked ZATCA settings')
            return
        logger.info(f'Skipping additional fields for {self.name} because of missing ZATCA settings')
        return

    if not settings.enable_zatca_integration:
        logger.info(f'Skipping additional fields for {self.name} because ZATCA integration is disabled in settings')
        return

    # Use ksa_compliance's own ignore list, so invoices it ignores (e.g. compliance checks) are skipped here too.
    if self.name in ksa_sales_invoice.IGNORED_INVOICES:
        logger.info(f"Skipping additional fields for {self.name} because it's in the ignore list")
        return

    if self.doctype == 'Sales Invoice' and self.is_consolidated:
        logger.info(f"Skipping additional fields for {self.name} because it's consolidated")
        return

    if frappe.db.get_value("Customer", self.customer, "dont_send_to_zatca"):
        logger.info(f"Skipping additional fields for {self.name} because customer {self.customer} is set to not send to ZATCA")
        return

    si_additional_fields_doc = SalesInvoiceAdditionalFields.create_for_invoice(self.name, self.doctype)
    precomputed_invoice = ZATCAPrecomputedInvoice.for_invoice(self.name)
    is_live_sync = settings.is_live_sync
    if precomputed_invoice:
        logger.info(f'Using precomputed invoice {precomputed_invoice.name} for {self.name}')
        si_additional_fields_doc.use_precomputed_invoice(precomputed_invoice)

        egs_settings = ZATCAEGS.for_device(precomputed_invoice.device_id)
        if not egs_settings:
            logger.warning(f'Could not find EGS for device {precomputed_invoice.device_id}')
        else:
            # EGS Setting overrides company-wide setting
            is_live_sync = egs_settings.is_live_sync

    si_additional_fields_doc.insert()
    if is_live_sync:
        # We're running in the context of invoice submission (on_submit hook). We only want to run our ZATCA logic if
        # the invoice submits successfully after on_submit is run successfully from all apps.
        frappe.utils.background_jobs.enqueue(
            _submit_additional_fields, doc=si_additional_fields_doc, enqueue_after_commit=True
        )
