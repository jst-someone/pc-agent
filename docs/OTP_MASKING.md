# Shared OTP Masking Specification

Shared across **PC (`assistant/otp.py`, `phone_link.py`, `assistant/audit.py`)** and **Android (`RemoteNotificationService.kt`, `PhoneLinkHandler.kt`)**, verified against the same corpus in [`protocol/fixtures/otp_cases.json`](../protocol/fixtures/otp_cases.json).

## 1. Policy

1. **Message previews & notifications mask verification codes by default** (`preview=True`), **without** requiring a context word (`otp`, `code`, `pin`, …) to be present in the same text.
2. **Explicit Reveal ("Show code"):** Conversation views keep OTPs masked until the user explicitly chooses **Show code** (and re-mask automatically when switching threads or hiding/pausing).
3. **Phone-before-wire masking:** Android masks SMS threads, conversation lists, and incoming SMS previews on the phone **before** sending them over `PhoneLinkHandler` / `PhoneNodeBridge`, unless the user explicitly revealed a thread.
4. **Telemetry & planner text (`context_required=True`):** General system/planner logs (`redact_otp` in `assistant/audit.py`) mask codes when OTP context keywords appear, preserving raw telemetry metrics (`RAM usage is 4096 MB`, ports, PIDs), while **assistant replies, TTS, notifications, activity logs, and SMS previews** mask all OTP patterns cleanly.

## 2. Shared Matching & Negative-Guard Rules

### Positive Patterns
1. **Prefixed codes:** `\b[A-Za-z]-(\d{4,8})\b` (e.g., `G-123456` -> `G-••••••`).
2. **Context-linked codes:** Within 40 characters before/after English/Hindi/Hinglish keywords (`otp`, `one-time`, `verification`, `verify`, `verified`, `code`, `passcode`, `pin`, `2fa`, `mfa`, `auth`, `login`, `log in`, `sign in`, `security`, `cvv`, `ओटीपी`, `कोड`, `पिन`, `पासकोड`, `सत्यापन`, `वेरिफिकेशन`, `वेरिफाई`, `लॉगिन`, `प्रमाणीकरण`, `kod`, `satyapan`), match `\d{4,8}`, `\d{3}[\s-]\d{3}`, or `use <4-8 digits> to <verb>`.
3. **Context-free preview candidates (`preview=True`):** Any standalone `\b(?:\d{3}[\s-]\d{3}|\d{4,8})\b` is masked **unless** matched by a negative guard below.

### Negative Guards (Never Mask When Context-Free)
When a candidate span is **not** directly triggered by an OTP context keyword:
- **Currency / bank amounts:** Immediately preceded by `Rs`, `Rs.`, `INR`, `USD`, `EUR`, `GBP`, `₹`, `$`, `€`, `£`, `MRP`, `amount`, `amt`, `bal`, `balance`, `paid`, `debited`, `credited`, `spent`, `bill`, `total`, or formatted with commas/decimals (`25,000`, `1499.00`).
- **Dates, years & times:** `19xx`/`20xx` years (`2026`), `dd/mm/yyyy`, `dd-mm-yyyy`, `yyyy-mm-dd`, `HH:MM`, or adjacent to month names (`Jan`–`Dec`).
- **Phone numbers:** 10+ digit sequences, `+CC ...`, `0XX-XXXXXXXX`, or preceded by `call`, `tel`, `mob`, `mobile`, `phone`, `helpline`, `contact`.
- **Order / tracking / reference / account IDs:** Preceded by `order`, `order id`, `order #`, `#`, `awb`, `tracking`, `ref`, `reference`, `txn`, `utr`, `invoice`, `ticket`, `case`, `a/c`, `account`, `card`, `xx` (e.g., `XX4821`).
- **Hardware / measurement units:** Followed by `MB`, `GB`, `KB`, `TB`, `Hz`, `MHz`, `GHz`, `ms`, `px`, `dp`, `mAh`, `km`, `kg`, `mins`, `sec`.

## 3. Corpus Accuracy Results (`protocol/fixtures/otp_cases.json`)

Evaluated identically in Python (`tests/test_group_a_ui.py`, `tests/test_gate_and_instant.py`) and Kotlin (`RemoteNotificationOtpTest.kt`) across **25** cases (16 positive, 9 negative):
- **False-negative rate:** `0 / 16` (**0.0%**)
- **False-positive rate:** `0 / 9` (**0.0%**)
