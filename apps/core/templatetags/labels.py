"""`{{ value|label }}`: readable text for the database's enum codes (docs/15 §2). The stored
values stay as documented in docs/02; only the display changes. Unknown codes pass through with
underscores as spaces."""

from django import template

register = template.Library()

LABELS = {
    "POS_Sale": "Shop sale",
    "PT_Package": "PT package",
    "Credit_Card": "Credit card",
    "QR_Pass": "QR pass",
    "RFID_Card": "RFID card",
    "Reception_Desk": "Reception desk",
    "Rejected_Expired": "Refused: expired",
    "Rejected_Frozen": "Refused: frozen",
    "Rejected_Cancelled": "Refused: cancelled",
    "Rejected_No_Sub": "Refused: no membership",
}


@register.filter
def label(value: object) -> str:
    text = "" if value is None else str(value)
    return LABELS.get(text, text.replace("_", " "))
