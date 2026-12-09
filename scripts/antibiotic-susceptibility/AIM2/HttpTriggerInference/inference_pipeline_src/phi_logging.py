"""
Helpers for keeping patient identifiers out of INFO-level logs.

INFO lines use ``patient_ref(...)``: a short keyed hash of the identifier.
The key is random per process, so the same patient gets the same ref for
the lifetime of a server (log lines for one request can still be matched
up), but the ref cannot be reversed or matched against another run's logs.
The raw MRN / FHIR id / DOB are only logged at DEBUG.
"""
import hashlib
import hmac
import os

_REF_KEY = os.urandom(32)


def patient_ref(identifier) -> str:
    """Return a non-reversible, per-process reference for a patient identifier."""
    if identifier is None or identifier == "":
        return "ref:none"
    digest = hmac.new(_REF_KEY, str(identifier).encode("utf-8"), hashlib.sha256)
    return "ref:" + digest.hexdigest()[:12]
