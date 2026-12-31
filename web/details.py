"""Facts about the business that only its owner can give. The public pages stay closed until every one is filled in."""

NAME = ""          # the legal name of the person or company that sells the plans
EMAIL = ""         # where customers write for help, refunds and privacy requests
ADDRESS = ""       # the postal address printed in the terms and the privacy policy
LAW = ""           # whose law governs the terms, such as "the State of Delaware, United States"
REFUNDS = ""       # the refund rule, in one or two full sentences
MAIL = ""          # the company that delivers the site's email
DATE = ""          # the day the privacy policy and terms take effect, such as "1 February 2027"

ASK = {"NAME": "business name", "EMAIL": "support email", "ADDRESS": "postal address", "LAW": "governing law",
       "REFUNDS": "refund rule", "MAIL": "email provider", "DATE": "start date"}


def missing():
    return [label for key, label in ASK.items() if not globals()[key].strip()]
