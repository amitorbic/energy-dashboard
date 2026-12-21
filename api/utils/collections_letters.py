"""
Collections letters: the templates, merge fields and compliance checks.

Pure code, no database. The controller (controllers/collections_letters.py)
gathers the fields for an account, renders a template here, and keeps the
result in the local outbox. Nothing in this module sends anything.

Where the wording comes from
----------------------------
LEGACY       copied from the company's old PHP collections portal
             (php_project/past/: dnp_send.php, demand_creator.php,
             demandeft_creator.php, mail_interface.php, *_action.php; and
             php_project/: pd_send.php, payment_plan.php), or from the standard
             emails staff sent from the operations mailbox, or written for
             this build and approved by the company (PROMISE_CONFIRM).
             Company phone numbers, addresses and emails were taken out and
             replaced by {company_*} fields that come from settings.
PLACEHOLDER  wording written for this build so the flow can be tested. It
             must be replaced by the company's approved letter. A placeholder
             can never be sent automatically.

Call scripts are the short spoken form of the matching email.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from utils.email_routing import get_tenant_display_name, get_tenant_website

TEMPLATES_VERSION = "2026.12-15"

FINAL_NOTICE_DAYS = 10   # the final notice gives this many days to pay or agree a plan

LEGACY = "LEGACY"
PLACEHOLDER = "PLACEHOLDER"

EMAIL = "EMAIL"
LETTER = "LETTER"      # a formal letter (PDF / mail); kept in the outbox as text for now
CALL = "CALL"

CUSTOMER = "CUSTOMER"
BROKER = "BROKER"

REVIEW = "REVIEW"      # a person reads the draft before it goes
AUTO = "AUTO"          # goes straight to the outbox when every check passes
MODES = (REVIEW, AUTO)


# =============================================================================
# COMPANY SETTINGS (per company, from the environment — like TENANT_MODULES)
# =============================================================================

COMPANY_FIELDS = {
    "company_name":         ("COLLECTIONS_COMPANY_NAME", get_tenant_display_name),
    "company_phone":        ("COLLECTIONS_COMPANY_PHONE", ""),
    "company_toll_free":    ("COLLECTIONS_COMPANY_TOLL_FREE", ""),
    "company_email":        ("COLLECTIONS_COMPANY_EMAIL", ""),
    "company_website":      ("COLLECTIONS_COMPANY_WEBSITE", get_tenant_website),
    "company_pay_address":  ("COLLECTIONS_COMPANY_PAY_ADDRESS", ""),
    "company_legal_address": ("COLLECTIONS_COMPANY_LEGAL_ADDRESS", ""),
}


def company_settings() -> dict[str, str]:
    """Values from the environment; name and website fall back to the portal's own."""
    return {
        k: (os.getenv(env) or (default() if callable(default) else default)).strip()
        for k, (env, default) in COMPANY_FIELDS.items()
    }


# =============================================================================
# STATE TEXT — the regulator paragraph and the phrases a notice must keep
# =============================================================================


@dataclass(frozen=True)
class StateText:
    complaint: str                          # "if you are not satisfied … file a complaint"
    dnp_required: tuple[str, ...]           # phrases the disconnect notice must contain
    verified: bool = False                  # True once compliance has signed off


STATE_TEXT: dict[str, StateText] = {
    "TX": StateText(
        complaint=(
            "If you are not satisfied with our response to your inquiry or complaint, you may "
            "file a complaint with the Public Utility Commission of Texas, Customer Protection "
            "Division, P.O. Box 13326, Austin, Texas 78711-3326; telephone (512) 936-7120 or "
            "toll-free in Texas (888) 782-8477. Hearing- and speech-impaired individuals with "
            "text telephones (TTY) may contact the commission at (512) 936-7136, or use Relay "
            "Texas at 711. Complaints may also be filed online at www.puc.texas.gov."
        ),
        dnp_required=(
            "DISCONNECTION NOTICE",
            "Earliest disconnection date",
            "deferred payment plan",
            "payment assistance",
            "Public Utility Commission of Texas",
        ),
    ),
}


def state_text(state_code: Optional[str]) -> Optional[StateText]:
    return STATE_TEXT.get((state_code or "").strip().upper())


# =============================================================================
# TEMPLATES
# =============================================================================


@dataclass(frozen=True)
class Template:
    key: str
    name: str
    channel: str                      # EMAIL | LETTER | CALL
    audience: str                     # CUSTOMER | BROKER
    source: str                       # LEGACY | PLACEHOLDER
    subject: str
    body: str
    steps: tuple[str, ...] = ()       # playbook steps this template is for
    situation: bool = False           # can be sent from an account at any stage
    manager: bool = False             # a manager must approve every one
    via_dnp_review: bool = False      # issued only when the DNP approval is granted
    attachment: Optional[str] = None  # another template sent with this one
    note: str = ""                    # for the person reviewing

    @property
    def fields(self) -> list[str]:
        return sorted(set(_FIELD.findall(self.subject + "\n" + self.body)))


_FIELD = re.compile(r"\{([a-z_]+)\}")

_SIGN = "{company_name} Collections Department\n{company_phone}\n{company_email}\n{company_website}"
_HOW_TO_PAY = ("You can pay online 24 hours a day, 7 days a week at {company_website}, or call our customer service "
               "line at {company_phone}, Monday to Friday 9am to 6pm CST.\n\n")

_CONFIDENTIAL = (
    "Confidentiality notice: this message and any attachments are confidential and may be "
    "protected by legal privilege. If you are not the intended recipient, any disclosure, "
    "copying, distribution or use of it is prohibited. If you received it in error, please "
    "notify us by replying and delete this copy from your system."
)

# The past-due email (pd_send.php, "Your <company> Account is Past Due"). The
# final reminder uses the same text; only its subject differs.
_PAST_DUE_BODY = (
    "Dear Customer,\n\n"
    "You are receiving this email because our system is showing that your electricity invoice "
    "associated with the below account number is now past due. Please bring the account current "
    "as soon as possible to avoid any interruption of your service.\n\n"
    "Account ID: {account_number}\n"
    "Account Name: {customer_name}\n"
    "Amount Due: ${amount_due}\n"
    "Due Date: {due_date}\n\n"
    "Payment can be made online 24 hours a day, 7 days a week at {company_website}, or call our "
    "customer service line at {company_phone}, Monday to Friday 9am to 6pm CST.\n\n"
    "If you wish to be set up on monthly auto pay, simply go to the link below to download the "
    "form. Return instructions are noted on the form. This is the best way to avoid any future "
    "late payments!\ntest.com/achform.pdf\n\n"
    "Simply reply to this email noting payment information if payment has been mailed or made to "
    "the account recently.\n\n"
    "Thank you very much for being a valued customer. Your prompt attention to this matter is "
    "very much appreciated.\n\n"
    "Sincerely,\n\n" + _SIGN + "\n\n" + _CONFIDENTIAL
)

# The final-bill email ("Outstanding balance inactive account", the company's saved
# letter). All three reminders use this text; only the subject differs.
_FINAL_BILL_BODY = (
    "Dear Customer,\n\n"
    "This email is to inform you that your inactive account number {account_number} "
    "({customer_name}), service address {service_address}, has a final past due balance of "
    "${amount_due}. Please be advised that if this balance stays unpaid, the account may be "
    "passed to a collection agency, or we may take legal action to recover it. Where your "
    "Agreement allows, legal fees and court costs may then be added to what you owe. We really "
    "would like to help you avoid all that and discuss your options in getting the amount paid "
    "in full, or agreeing a payment plan.\n\n"
    "Simply reply to this email noting payment information if payment has been mailed or made "
    "to the account recently.\n\n"
    "Thanks & Regards,\n\n" + _SIGN
)

TEMPLATES: tuple[Template, ...] = (
    # ---------------------------------------------------------------- ACTIVE
    Template(
        "REMINDER", "Past-due reminder", EMAIL, CUSTOMER, LEGACY,
        subject="Your {company_name} Account is Past Due: {account_number}",
        body=_PAST_DUE_BODY,
        steps=("A1_REMINDER",),
        note="The past-due notification from pd_send.php. Amount and due date were added. The "
             "autopay form link is a test address: replace it before real use.",
    ),
    Template(
        "FINAL_REMINDER", "Final reminder before disconnect notice", EMAIL, CUSTOMER, LEGACY,
        subject="Final Reminder: Your {company_name} Account is Past Due: {account_number}",
        body=_PAST_DUE_BODY,
        steps=("A3_FINAL",),
        note="Same wording as the past-due reminder; only the subject changes (decided 2026-12-19).",
    ),
    Template(
        "BROKER_NOTICE", "Broker: unable to collect", EMAIL, BROKER, LEGACY,
        subject="Past due amount of {customer_name}",
        body=(
            "Customer: {customer_name}\n{esiid}, {service_address}\n\n"
            "{broker_name},\n\n"
            "We are unable to collect past due amounts from the customer referenced above "
            "(${amount_due}, {days_late} days past due). This customer is now eligible for a "
            "Disconnect for Non-Pay. Can you please contact the customer on our behalf or get us "
            "current contact information?\n\n"
            "Thank you very much in advance,\n{company_name} Collections Dept."
        ),
        steps=("A4_BROKER", "I3_BROKER"),
        note="From asap_action.php / pls_call_action.php / inactive_action.php. For an inactive "
             "account the 'eligible for a Disconnect' sentence does not apply; edit before sending.",
    ),
    Template(
        "DNP_NOTICE", "Disconnection notice", LETTER, CUSTOMER, LEGACY,
        subject="Disconnection notice: account {account_number}",
        body=(
            "{company_name}\n\n"
            "{customer_name}\n"
            "Account #: {account_number}\n"
            "{service_address}\n"
            "ESI-ID #: {esiid}\n"
            "Amount past due: ${amount_due}\n"
            "Date: {today}\n"
            "Earliest disconnection date: {earliest_disconnect_date}\n\n"
            "DISCONNECTION NOTICE\n\n"
            "Our records indicate that your account is past due and subject to disconnection for "
            "nonpayment. To avoid a service disconnect, you need to pay the full amount due listed "
            "above to our office within 10 days of this Disconnection Notice.\n\n"
            "If you already made payment, please contact us to confirm payment. Failure to take "
            "action will result in service interruption. If you need assistance in paying your "
            "bill by the due date, or are ill and unable to pay your bill, you may be able to make "
            "an alternate payment arrangement, establish a deferred payment plan, or possibly "
            "secure payment assistance. Please contact {company_name} for more information.\n\n"
            "In accordance with your Terms of Service, if payment of your past due balance is not "
            "received within 10 days of this Disconnection Notice and a disconnection transaction "
            "has been processed by your transmission and distribution utility (TDU), your account "
            "will be charged a disconnection fee by your TDU and {company_name}. In addition, your "
            "account will be charged a reconnect fee from your TDU and {company_name} if they "
            "process a reconnect transaction for your account. If your service is disconnected "
            "and payment is not made to restore service within 5 days of disconnection, your "
            "account will be subject to early termination fees as stated in your Agreement.\n\n"
            "If your account is not brought current, we may pursue legal action by forwarding it "
            "to our attorney to a) recover past due amounts, and b) recover any amount that may "
            "result from termination of the contract, and legal fees where your Agreement allows.\n\n"
            "The consequences may include high deposits for re-connection and a higher rate for "
            "service in the future. If {company_name} holds a deposit for your account, it will be "
            "applied to your final bill (if applicable) and the remaining deposit will be either "
            "returned or transferred to the new REP, at the customer's designation and with the "
            "consent of both REPs. Please call us with any questions, toll-free at "
            "{company_toll_free}. Payments can also be made online 24 hours a day, 7 days a week "
            "at {company_website}.\n\n"
            "{state_complaint}\n\n"
            "Sincerely,\n\nCredit Collections Team\n{company_phone}\n{company_website}"
        ),
        steps=("A5_DNP_REVIEW",),
        via_dnp_review=True,
        manager=True,
        note="From past/dnp_send.php. The PUC paragraph now comes from the state text (the old "
             "web address was out of date). Issued only when the DNP review is approved; the "
             "earliest disconnection date is the notice date plus the state's notice days.",
    ),
    # ---------------------------------------------------------------- INACTIVE
    Template(
        "INACTIVE_NOTICE", "Final bill: first reminder", EMAIL, CUSTOMER, LEGACY,
        subject="First Reminder: Outstanding Balance for Inactive Account: {account_number}",
        body=_FINAL_BILL_BODY,
        steps=("I1_NOTICE", "I1_AGAIN"),
        note="The company's saved letter (2019). Left out: 'an additional 30% from the total amount "
             "due', because no such charge was found in the old contract.",
    ),
    Template(
        "INACTIVE_SECOND", "Final bill: second reminder", EMAIL, CUSTOMER, LEGACY,
        subject="Second Reminder: Outstanding Balance for Inactive Account: {account_number}",
        body=_FINAL_BILL_BODY,
        steps=("I4_SECOND",),
        note="Collection letter 1. Same wording as the first reminder; only the subject changes "
             "(decided 2026-12-19). Also post a printed copy to the billing address.",
    ),
    Template(
        "INACTIVE_THIRD", "Final bill: third reminder", EMAIL, CUSTOMER, LEGACY,
        subject="Third Reminder: Outstanding Balance for Inactive Account: {account_number}",
        body=_FINAL_BILL_BODY,
        steps=("I4_THIRD",),
        note="Collection letter 2 (2020 timeline). Same wording as the first reminder; only the subject "
             "changes. Also post a printed copy to the billing address.",
    ),
    Template(
        "AGENCY_NOTICE", "Final notice before a collection agency", EMAIL, CUSTOMER, PLACEHOLDER,
        subject="Final Notice: Outstanding Balance for Inactive Account: {account_number}",
        body=(
            "Dear Customer,\n\n"
            "We have not received payment of the final bill on your inactive account {account_number} "
            "({customer_name}), nor an answer to our letters and calls. The amount owed is ${amount_due}.\n\n"
            "Please pay the full amount, or contact us to agree a payment plan, by {final_notice_date}. "
            "If we have not heard from you by then, the account will be passed to a collection agency.\n\n"
            "If you have already paid, or believe this is a mistake, please reply to this email or call "
            "{company_phone}.\n\n"
            "Regards,\n\n" + _SIGN
        ),
        steps=("I6_FINAL_NOTICE",),
        manager=True,
        note="New wording from the 2020 final notice, without its warnings about what an agency may "
             "do. Needs a compliance check before real use. A manager sends every one.",
    ),
    Template(
        "DEMAND_LETTER", "Demand letter", LETTER, CUSTOMER, LEGACY,
        subject="DEMAND LETTER for Electricity Account # {account_number}",
        body=(
            "{company_name} Legal Department\n{today}\n\nVia Email and Certified Mail\n\n"
            "{customer_name}\nAttn: {attention_name}\n{service_address}\n\n"
            "RE: DEMAND LETTER for Electricity Account # {account_number}\n\n"
            "Dear {attention_name},\n\n"
            "This letter is regarding the demand for payment of the outstanding balance of "
            "${amount_due} with {company_name}. This amount is for electricity service rendered "
            "pursuant to the Electric Service Agreement signed between you and {company_name}.\n\n"
            "Please be advised that there will only be one demand for payment. Payment is to be "
            "made to satisfy this debt in its entirety for the amount stated above to "
            "{company_name} within ten (10) days of receipt of this letter. If payment is not "
            "forthcoming and no arrangements are made to satisfy the debt within the timeline, we "
            "may pursue legal action to collect this debt, and request the remedies available by "
            "law. In that case we may ask the court to award attorney's fees, legal expenses and "
            "court costs against you, where your Agreement and Texas Civil Practice & Remedies Code "
            "Chapter 38 allow.\n\n"
            "To avoid further legal action, please call {company_phone} to make payment "
            "arrangements within the given timeline. Payments can be made by credit card, auto "
            "debit or cash deposit. Alternatively, you may send a check payable to {company_name} "
            "to {company_pay_address}.\n\n"
            "Please contact us immediately on receipt of this letter so we can discuss an amicable "
            "resolution of this matter. For further questions about this debt, please call or "
            "email us at {company_email}. You must address this situation now.\n\n"
            "Sincerely,\n\n{company_name} Legal Department\n{company_legal_address}\n"
            "{company_phone}\n{company_email}"
        ),
        steps=("I5_DEMAND",),
        manager=True,
        attachment="DEMAND_COVER",
        note="From past/demand_creator.php. Use DEMAND_LETTER_ETF when there is an early "
             "termination fee. The Texas code citation needs compliance sign-off for other states.",
    ),
    Template(
        "DEMAND_LETTER_ETF", "Demand letter with early termination fee", LETTER, CUSTOMER, LEGACY,
        subject="DEMAND LETTER for Electricity Account # {account_number}",
        body=(
            "{company_name} Legal Department\n{today}\n\nVia Email and Certified Mail\n\n"
            "{customer_name}\nAttn: {attention_name}\n{service_address}\n\n"
            "RE: DEMAND LETTER for Electricity Account # {account_number}\n\n"
            "Dear {attention_name},\n\n"
            "This letter is regarding the demand for payment of the outstanding balance of "
            "${amount_due} with {company_name}. This amount consists of ${usage_balance} in usage "
            "balance for electricity service rendered by {company_name} and ${etf_amount} in Early "
            "Termination Penalty due to terminating your contract early. The amount is calculated "
            "pursuant to the terms of service under the Electric Service Agreement signed between "
            "you and {company_name}. Demand is now made for payment of the debt.\n\n"
            "Please be advised that there will only be one demand for payment. Payment is to be "
            "made to satisfy this debt in its entirety for the amount stated above to "
            "{company_name} within ten (10) days of receipt of this letter. If payment is not "
            "forthcoming and no arrangements are made to satisfy the debt within the timeline, we "
            "may pursue legal action to collect this debt, and request the remedies available by "
            "law. In that case we may ask the court to award attorney's fees, legal expenses and "
            "court costs against you, where your Agreement and Texas Civil Practice & Remedies Code "
            "Chapter 38 allow.\n\n"
            "To avoid further legal action, please call {company_phone} to make payment "
            "arrangements within the given timeline. Payments can be made by credit card, auto "
            "debit or cash deposit. Alternatively, you may send a check payable to {company_name} "
            "to {company_pay_address}.\n\n"
            "Sincerely,\n\n{company_name} Legal Department\n{company_legal_address}\n"
            "{company_phone}\n{company_email}"
        ),
        steps=("I5_DEMAND",),
        manager=True,
        attachment="DEMAND_COVER",
        note="From past/demandeft_creator.php.",
    ),
    Template(
        "DEMAND_COVER", "Demand letter cover email", EMAIL, CUSTOMER, LEGACY,
        subject="FINAL NOTICE - Demand Letter for your Electricity Final Invoice",
        body=(
            "Dear Customer,\n\n"
            "A demand letter for your electricity invoice is attached. You received this letter "
            "because you have an outstanding balance for your final invoice with {company_name} "
            "that has not been paid many days past the due date.\n\n"
            "If the balance is not paid, or a payment plan agreed, within the time the letter "
            "gives, the account may be passed to a collection agency, or we may take legal action "
            "to recover it.\n\n"
            "If you think you have received this by mistake or a payment has been made to the "
            "account, please reply to this email or call our Collections Department at "
            "{company_phone}.\n\nThank you,\n\n" + _SIGN + "\n\n" + _CONFIDENTIAL
        ),
        note="From past/mail_interface.php. Sent with the demand letter.",
    ),
    Template(
        "LAST_NOTICE", "Final bill: final reminder", EMAIL, CUSTOMER, LEGACY,
        subject="Final Reminder: Outstanding Balance for Inactive Account: {account_number}",
        body=_FINAL_BILL_BODY,
        steps=("I4B_FINAL",),
        manager=True,
        note="Same wording as the first reminder; only the subject changes (decided 2026-12-19).",
    ),
    # ---------------------------------------------------------------- ANY STAGE
    Template(
        "RETURNED_PAYMENT", "Returned payment", EMAIL, CUSTOMER, LEGACY,
        subject="Payment Failure notification - {customer_name}, Account {account_number}",
        body=(
            "Dear Customer,\n\n"
            "This is in reference to your recent payment. We would like to inform you that the "
            "payment didn't clear. Please check and clear the due amount of ${amount_due} at the "
            "earliest, or share the details if paid already.\n\n"
            "Payment can be made online 24 hours a day, 7 days a week at {company_website}.\n\n"
            "OR\n\n"
            "If you do not have access to the internet, please contact our customer service line at "
            "{company_phone}, Monday to Friday 9am to 6pm CST.\n\n"
            "Thank you very much for being a valued customer. Your prompt attention to this matter "
            "is very much appreciated.\n\n"
            "Regards,\n\n" + _SIGN + "\n\n" + _CONFIDENTIAL
        ),
        situation=True,
        note="The company's saved letter (2019). The amount was added. Left out: 'We tried reaching "
             "you on your phone', which is only true after a call.",
    ),
    Template(
        "PAYMENT_ARRANGEMENT", "Payment arrangement / deferred payment plan", EMAIL, CUSTOMER, LEGACY,
        subject="Your payment arrangement: account {account_number}",
        body=(
            "Dear Customer,\n\n"
            "This confirms the deferred payment plan for electricity account {account_number} "
            "({customer_name}). It allows you to pay the previously agreed installments in the "
            "amounts and on the dates below. You pay a portion of the past due amount in addition "
            "to your ongoing monthly charges.\n\n"
            "Total outstanding balance: ${amount_due}\n"
            "{plan_terms}\n\n"
            "Late installment payments will incur a 5% late fee. If you do not keep to the "
            "agreement, the account may again be subject to disconnection.\n\n"
            "Entering into this plan gives {company_name} the right to put a switch hold on your "
            "account until the full balance is paid. An account in switch-hold status will not be "
            "able to buy electricity from other Retail Electric Providers until the total owed "
            "balance is paid. If you are disconnected for non-payment while the switch hold is in "
            "place, you will still be required to pay the full balance before we can re-connect "
            "your electricity.\n\n"
            "If this does not reflect what you discussed with us by email or by phone, please "
            "contact us at {company_phone} before making the first payment.\n\n"
            "Respectfully,\n\n" + _SIGN
        ),
        situation=True,
        note="From payment_plan.php. The installments come from the plan recorded on the Today page; "
             "fill them in by hand if none was recorded. Left out on purpose: "
             "the old line allowing disconnection 'without additional notice' (Texas requires a "
             "notice), and the bank details / debit form. The late fee and switch hold need "
             "compliance sign-off.",
    ),
    Template(
        "PROMISE_CONFIRM", "Promise-to-pay confirmation", EMAIL, CUSTOMER, LEGACY,
        subject="Promise to Pay Confirmation: Account {account_number}",
        body=(
            "Dear Customer,\n\n"
            "Thank you for contacting us about your account. This email confirms the payment you "
            "agreed to make:\n\n"
            "Account ID: {account_number}\n"
            "Account Name: {customer_name}\n"
            "Payment Amount: ${amount_due}\n"
            "Payment Date: on or before {promise_date}\n\n"
            "This arrangement does not change the due date of your bill. Your account remains past "
            "due until the payment is received, and you may continue to receive past-due notices. "
            "Our normal collection process continues until your balance is paid.\n\n"
            "Payment can be made online 24 hours a day, 7 days a week at {company_website}, or call "
            "our customer service line at {company_phone}, Monday to Friday 9am to 6pm CST.\n\n"
            "If any of these details are incorrect, please contact us right away.\n\n"
            "Thank you for your prompt attention to this matter.\n\n"
            "Sincerely,\n\n" + _SIGN
        ),
        situation=True,
        note="Written for this build and approved 2026-12-19. The amount is the full "
             "balance: change it if the customer promised only part of it.",
    ),
    Template(
        "PAYMENT_RECEIVED", "Payment received", EMAIL, CUSTOMER, LEGACY,
        subject="Payment Confirmation: account {account_number}",
        body=(
            "Dear Customer,\n\n"
            "This is to confirm that a payment has been received and will be posted to your "
            "account.\n\n"
            "Customer Number: {account_number}\n"
            "Name: {customer_name}\n\n"
            "Sincerely,\n\n" + _SIGN
        ),
        situation=True,
        note="From the operations mailbox, 'Payment Confirmation' (2020-2021). The bank and card "
             "lines were left out on purpose.",
    ),
    # ---- answers to a customer's email ------------------------------------
    Template(
        "REPLY_OPTIONS", "Answer: pay in full or a payment plan", EMAIL, CUSTOMER, PLACEHOLDER,
        subject="Your past due balance: account {account_number}",
        body=(
            "Dear Customer,\n\n"
            "Thank you for your reply about electricity account {account_number} ({customer_name}). "
            "The past due balance is ${amount_due}.\n\n"
            "{pay_by_line}\n\n"
            "If you cannot pay the full balance, we can set up a payment plan: you make a first "
            "payment now and pay the rest on an agreed date. Reply with the amount you can pay now "
            "and the date for the rest.\n\n" + _HOW_TO_PAY +
            "Sincerely,\n\n" + _SIGN
        ),
        situation=True,
        note="For a reply with no date, a date that is too late, or an offer of only part of the balance.",
    ),
    Template(
        "REPLY_MANAGER", "Answer: later date needs approval", EMAIL, CUSTOMER, PLACEHOLDER,
        subject="Your request for a later payment date: account {account_number}",
        body=(
            "Dear Customer,\n\n"
            "Thank you for your reply. You asked to pay the past due balance of ${amount_due} on "
            "account {account_number} ({customer_name}) by {promise_date}.\n\n"
            "This date has to be approved and we will let you know the decision. It is not approved "
            "yet: your bill is still due and our normal collection process continues.\n\n"
            "If you can make a payment now, please reply with the amount and we can set up a payment "
            "plan for the rest.\n\n" + _HOW_TO_PAY +
            "Sincerely,\n\n" + _SIGN
        ),
        situation=True,
        note="Sent while a manager decides on a date after the DNP date.",
    ),
    Template(
        "REPLY_PAID", "Answer: customer says it is paid", EMAIL, CUSTOMER, PLACEHOLDER,
        subject="Your payment: account {account_number}",
        body=(
            "Dear Customer,\n\n"
            "Thank you for letting us know about your payment on account {account_number} "
            "({customer_name}). We are checking it. Our records still show a past due balance of "
            "${amount_due}.\n\n"
            "To help us find the payment, please reply with the date, the amount, how you paid and the "
            "confirmation number. Please do not send card or bank account numbers.\n\n"
            "If the payment was not completed, please pay the balance now.\n\n" + _HOW_TO_PAY +
            "Sincerely,\n\n" + _SIGN
        ),
        situation=True,
        note="A person checks the payment. The balance stands until it shows.",
    ),
    Template(
        "REPLY_BILLING", "Answer: billing question passed on", EMAIL, CUSTOMER, PLACEHOLDER,
        subject="Your billing question: account {account_number}",
        body=(
            "Dear Customer,\n\n"
            "Thank you for your reply about account {account_number} ({customer_name}). We passed your "
            "question about the bill to our billing team, and they will answer you. If anything on the "
            "bill needs to be corrected, it will be credited to your account.\n\n"
            "The due date of the bill does not change. The past due balance is ${amount_due}. "
            "{pay_by_line}\n\n" + _HOW_TO_PAY +
            "Sincerely,\n\n" + _SIGN
        ),
        situation=True,
        note="Operations handles the question. The bill stays due and the steps go on.",
    ),
    Template(
        "REPLY_PERSON", "Answer: a person will contact you", EMAIL, CUSTOMER, PLACEHOLDER,
        subject="Your message: account {account_number}",
        body=(
            "Dear Customer,\n\n"
            "Thank you for your message about account {account_number} ({customer_name}). A member of "
            "our team will contact you. You can also call us at {company_phone}, Monday to Friday 9am "
            "to 6pm CST.\n\n"
            "Sincerely,\n\n" + _SIGN
        ),
        situation=True,
        note="For a request to talk to someone, a medical need or another hardship.",
    ),
    Template(
        "BROKER_DNP_PERMISSION", "Broker: seeking permission to DNP", EMAIL, BROKER, LEGACY,
        subject="Seeking permission to DNP an account of {customer_name}",
        body="Hi,\n\nWe seek permission to DNP an account of {customer_name} ({esiid}).\n\n"
             "{company_name} Collections Dept.",
        situation=True,
        note="From the old action pages, sent to the broker when DNP was requested.",
    ),
    Template(
        "DEPOSIT_REQUEST", "Additional deposit notification", LETTER, CUSTOMER, LEGACY,
        subject="Additional deposit notification: account {account_number}",
        body=(
            "{today}\n\n{customer_name}\n{service_address}\n\nADDITIONAL DEPOSIT NOTIFICATION\n\n"
            "It has come to our attention that your electric bill is regularly paid many days past "
            "the due date. In order to reduce our risk and keep costs down for all of our customers "
            "we find it necessary to take one of the following two actions:\n\n"
            "1. Require an executed EFT authorization allowing us to draft your bank account monthly "
            "for your electric bill, or\n"
            "2. Require an additional deposit of 2 months' usage. The amount you need to pay is "
            "${deposit_amount}.\n\n"
            "If we do not receive this within 10 days from the date of this letter, we will have "
            "to disconnect you for non-payment.\n\nSincerely,\n\n" + _SIGN
        ),
        situation=True,
        manager=True,
        note="From past/deposit_download.php. Not part of the playbook; deposit rules need compliance sign-off.",
    ),
    # ---------------------------------------------------------------- CALL SCRIPTS
    Template(
        "CALL_REMINDER", "Reminder call script", CALL, CUSTOMER, PLACEHOLDER,
        subject="Reminder call",
        body=(
            "Hello, this is [your name] from {company_name}, calling about electricity account "
            "{account_number} for {customer_name}.\n"
            "Our records show ${amount_due} past due since {due_date}.\n"
            "Can you make that payment today? If not, when can you pay?\n"
            "• If they need help: offer a payment arrangement.\n"
            "• If they say it's paid: take the date and method, and say we'll confirm.\n"
            "• Record: Talked, No answer, or Promised (with the date)."
        ),
        steps=("A2_CALL",),
        note="Short form of the reminder email. Calls only within {contact_hours}.",
    ),
    Template(
        "CALL_COLLECTION", "Collection call script (inactive)", CALL, CUSTOMER, PLACEHOLDER,
        subject="Collection call",
        body=(
            "Hello, this is [your name] from {company_name}, calling about the final bill on "
            "electricity account {account_number} for {customer_name}.\n"
            "The balance of ${amount_due} is {days_late} days past due.\n"
            "Can you pay that today, or would a payment arrangement help?\n"
            "• If they question the charges: pass it to Operations. The bill is still due: ask for payment.\n"
            "• Record: Talked, No answer, or Promised (with the date)."
        ),
        steps=("I2_CALL", *(f"I2_CALL_{n:02d}" for n in range(2, 16))),   # every inactive collection call
        note="Short form of the final-bill notice.",
    ),
    Template(
        "CALL_BOUNCE", "Returned payment call script", CALL, CUSTOMER, PLACEHOLDER,
        subject="Returned payment call",
        body=(
            "Hello, this is [your name] from {company_name}, calling about electricity account "
            "{account_number} for {customer_name}.\n"
            "Your recent payment was returned by the bank, so ${amount_due} is now past due.\n"
            "Can you make a replacement payment today?\n"
            "• Ask whether the autopay details need updating.\n"
            "• Record: Talked, No answer, or Promised (with the date)."
        ),
        steps=("RED_BOUNCE_CALL",),
        note="Short form of the returned-payment email.",
    ),
)

_BY_KEY = {t.key: t for t in TEMPLATES}


def template(key: str) -> Optional[Template]:
    return _BY_KEY.get(key)


def template_for_step(step_key: str, has_etf: bool = False) -> Optional[Template]:
    """The template a playbook step uses (the ETF demand letter when there is a fee)."""
    if step_key == "I5_DEMAND":
        return _BY_KEY["DEMAND_LETTER_ETF" if has_etf else "DEMAND_LETTER"]
    for t in TEMPLATES:
        if step_key in t.steps:
            return t
    return None


def can_auto(t: Template) -> bool:
    """Only approved company wording, for letters no manager has to sign, may go without review."""
    return t.source != PLACEHOLDER and not t.manager and not t.via_dnp_review and t.channel != CALL


# =============================================================================
# RENDERING
# =============================================================================


def money(v) -> str:
    try:
        return f"{float(v):,.2f}"
    except (TypeError, ValueError):
        return ""


def render(text: str, fields: dict[str, str]) -> tuple[str, list[str]]:
    """Fill {field}s. Returns the text and the fields that had no value (left as [field])."""
    missing: list[str] = []

    def sub(m: re.Match) -> str:
        v = fields.get(m.group(1))
        if v is None or str(v).strip() == "":
            missing.append(m.group(1))
            return f"[{m.group(1)}]"
        return str(v)

    return _FIELD.sub(sub, text), missing


# =============================================================================
# COMPLIANCE CHECKS
# =============================================================================

BLOCK = "BLOCK"   # cannot go to the outbox until fixed
WARN = "WARN"     # a person must review it (no automatic sending)


@dataclass
class Check:
    level: str
    message: str

    def as_dict(self) -> dict:
        return {"level": self.level, "message": self.message}


@dataclass
class AccountState:
    """What the checks need to know about the account right now."""
    state_code: str = "TX"
    is_paid: bool = False
    is_disputed: bool = False
    is_legal: bool = False
    legal_claim: bool = False         # they mentioned a lawyer or bankruptcy and nobody checked it yet
    is_payment_plan: bool = False
    promise_open: bool = False        # approved promise or paid-into plan: the DNP waits
    promise_status: str = "OPEN"      # PROMISE_* in collections_playbook
    recipient: str = ""


# These wait for an open billing review (Operations) an approved promise
# or a payment plan whose first payment came in.
_DNP_LETTERS = ("DNP_NOTICE", "BROKER_DNP_PERMISSION")

_UNFILLED = re.compile(r"\[[a-z_]+\]")
# Bracketed instructions a person must replace, e.g. "[Installment amounts and dates]".
_TODO = re.compile(r"\[[A-Z][^\]\n]{2,80}\]")


def checks(t: Template, subject: str, body: str, acct: AccountState) -> list[Check]:
    out: list[Check] = []
    full = subject + "\n" + body

    if t.channel != CALL:
        if t.audience == CUSTOMER and acct.is_paid:
            out.append(Check(BLOCK, "The account is paid."))
        demands = t.key not in ("PAYMENT_RECEIVED", "PAYMENT_ARRANGEMENT", "PROMISE_CONFIRM")
        if t.key in _DNP_LETTERS and acct.is_disputed:
            out.append(Check(BLOCK, "Billing review open with Operations: the DNP waits until it is finished."))
        if t.key in _DNP_LETTERS and acct.promise_open:
            out.append(Check(BLOCK, "Approved promise or payment plan: the DNP waits until that date has passed."))
        if t.key == "PROMISE_CONFIRM" and acct.promise_status in ("NEEDS_APPROVAL", "NOT_APPROVED"):
            out.append(Check(BLOCK, "The promised date is after the DNP date and no manager has approved it."))
        if t.key == "PROMISE_CONFIRM" and acct.promise_status in ("PLAN_OFFERED", "PLAN_PAID"):
            out.append(Check(BLOCK, "This is a payment plan: use the payment arrangement letter."))
        if acct.legal_claim:
            out.append(Check(BLOCK, "The customer mentioned a lawyer or bankruptcy: a person has to check it first."))
        if demands and acct.is_legal:
            out.append(Check(BLOCK, "The account is with legal: letters go through them."))
        if demands and acct.is_payment_plan and t.key != "RETURNED_PAYMENT":
            out.append(Check(WARN, "The account is on a payment plan: make sure a payment was missed."))
        if t.channel == EMAIL and "@" not in (acct.recipient or ""):
            who = "broker" if t.audience == BROKER else "customer"
            out.append(Check(BLOCK, f"No email address for the {who}."))

    if _UNFILLED.search(full):
        names = sorted(set(m.strip("[]") for m in _UNFILLED.findall(full)))
        out.append(Check(BLOCK, "Fields with no value: " + ", ".join(names) + "."))
    if _TODO.search(body) and t.channel != CALL:
        out.append(Check(BLOCK, "The draft still has text in [brackets] to fill in."))

    st = state_text(acct.state_code)
    if t.key == "DNP_NOTICE":
        if st is None:
            out.append(Check(BLOCK, f"No disconnect-notice wording is set up for state {acct.state_code}."))
        else:
            low = full.lower()
            for phrase in st.dnp_required:
                if phrase.lower() not in low:
                    out.append(Check(BLOCK, f"The notice must say \"{phrase}\"."))
    if "{state_complaint}" in t.body and st is not None and not st.verified:
        out.append(Check(WARN, f"The {acct.state_code} regulator paragraph has not been signed off by compliance."))

    if t.source == PLACEHOLDER and t.channel != CALL:
        out.append(Check(WARN, "Placeholder wording: replace it with the approved letter before real use."))
    return out


def blocked(found: list[Check]) -> bool:
    return any(c.level == BLOCK for c in found)


def describe_templates(modes: dict[str, str]) -> list[dict]:
    out = []
    for t in TEMPLATES:
        out.append({
            "key": t.key, "name": t.name, "channel": t.channel, "audience": t.audience,
            "source": t.source, "steps": list(t.steps), "situation": t.situation,
            "manager": t.manager, "via_dnp_review": t.via_dnp_review,
            "attachment": t.attachment, "note": t.note, "fields": t.fields,
            "subject": t.subject, "body": t.body,
            "mode": modes.get(t.key, REVIEW) if can_auto(t) else REVIEW,
            "can_auto": can_auto(t),
        })
    return out


def earliest_disconnect(notice_on: date, notice_days: int) -> date:
    return notice_on + timedelta(days=notice_days)
