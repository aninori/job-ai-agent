"""
Regex-based error categorizer — converts raw error_message strings into ErrorCategory values.
No LLM involved; runs synchronously and fast.
"""
from __future__ import annotations

import re

from models.schemas import ErrorCategory

_PATTERNS: list[tuple[ErrorCategory, re.Pattern[str]]] = [
    (ErrorCategory.ACCOUNT_REQUIRED, re.compile(
        r"account|sign.?in|create.?a.?workday|login.?required|must.?log.?in|register.?to.?apply",
        re.IGNORECASE,
    )),
    (ErrorCategory.CAPTCHA, re.compile(
        r"captcha|recaptcha|bot.?detection|challenge|human.?verification|are.?you.?a.?robot",
        re.IGNORECASE,
    )),
    (ErrorCategory.TIMEOUT, re.compile(
        r"timed?.?out|ERR_TIMED_OUT|read.?timeout|connection.?timeout|navigation.?timeout",
        re.IGNORECASE,
    )),
    (ErrorCategory.FORM_FILL, re.compile(
        r"required.?field|cannot.?be.?blank|please.?fill|this.?field.?is.?required"
        r"|form.?submission.?error|please.?complete|missing.?required|invalid.?email"
        r"|invalid.?phone|country.*select|select.*country",
        re.IGNORECASE,
    )),
    (ErrorCategory.ATS_DETECTION, re.compile(
        r"unsupported.?ats|not.?greenhouse|not.?lever|modal.?fail|skipped.*ats"
        r"|no.?submit.?button|submit.?button.?not.?found|ats.?not.?detected"
        r"|workday.*unsupported|icims.*unsupported",
        re.IGNORECASE,
    )),
    (ErrorCategory.NETWORK, re.compile(
        r"ERR_NAME_NOT_RESOLVED|connection.?refused|network.?error|DNS|name.?resolution"
        r"|unreachable|socket|connection.?reset|connection.?error",
        re.IGNORECASE,
    )),
]


def categorize_error(error_message: str | None) -> ErrorCategory:
    """Return the most specific ErrorCategory matching the error_message."""
    if not error_message:
        return ErrorCategory.UNKNOWN
    for category, pattern in _PATTERNS:
        if pattern.search(error_message):
            return category
    return ErrorCategory.UNKNOWN
