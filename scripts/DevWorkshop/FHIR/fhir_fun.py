"""Stanford Health Care Epic FHIR R4 & Vendor Services Python helpers.

Recommended usage (Backend OAuth 2.0):
    Ask a current lab member for the actual EPIC_* URLs, client ID, and private key.

    export EPIC_CLIENT_ID="YOUR_CLIENT_ID"
    export EPIC_PRIVATE_KEY_PATH="/path/to/privatekey.pem"
    export EPIC_TOKEN_URL="https://<ask-lab-member>/oauth2/token"
    export EPIC_FHIR_BASE="https://<ask-lab-member>/api/FHIR/R4"

    from fhir_fun import init_epic_api

    api = init_epic_api()
    patient = api.resolve_patient("1234567")
    encounter = api.resolve_encounter(patient["id"], csn="987654321")
    labs = api.get_labs(patient["id"], encounter["id"])

Legacy Basic Auth helpers (using env_vars.sh) are preserved at the bottom of
this file for backwards compatibility.
"""

from __future__ import annotations

from base64 import b64decode
from datetime import datetime
from html.parser import HTMLParser
import os
from pathlib import Path
from threading import Lock
import time
from typing import Any, Mapping
from urllib.parse import urlencode, urljoin, urlparse
from uuid import uuid4

import requests
from requests.auth import HTTPBasicAuth

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv is only needed for legacy env_vars.sh loading
    load_dotenv = None


CENSUS_RESOURCE_PATH = "/GETCENSUSBYUNIT3/UnitCensus3"


# ---------------------------------------------------------------------------
# Backend OAuth 2.0 (RS384 JWT) Client & FHIR R4 Helpers
# ---------------------------------------------------------------------------


class OAuth2Client:
    """Backend OAuth 2.0 client using an RS384 JWT assertion.

    Handles token exchange, caching, and a single automatic refresh on HTTP 401.
    Clinical requests are restricted to read-only GET.
    """

    def __init__(
        self,
        client_id: str,
        private_key: str,
        token_url: str,
        *,
        fhir_base: str,
        census_base: str | None = None,
        key_id: str | None = None,
        scope: str | None = None,
        timeout_seconds: int = 90,
    ) -> None:
        if not client_id or not private_key:
            raise ValueError("client_id and private_key are required")
        for url in (token_url, fhir_base, *([census_base] if census_base else [])):
            parsed = urlparse(url)
            if (
                parsed.scheme != "https"
                or not parsed.netloc
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "Configure HTTPS token/FHIR/census URLs without credentials, query, or fragment"
                )
        self.client_id = client_id
        self.private_key = private_key
        self.token_url = token_url
        self.fhir_base = fhir_base.rstrip("/")
        self.census_url = (
            census_base.rstrip("/") + CENSUS_RESOURCE_PATH if census_base else None
        )
        self.key_id = key_id
        self.scope = scope
        self.timeout_seconds = timeout_seconds
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._lock = Lock()

    def _fetch_new_token(self) -> None:
        try:
            import jwt
        except ImportError as exc:
            raise ImportError(
                'PyJWT with cryptography is required: pip install "PyJWT[crypto]"'
            ) from exc

        assertion = jwt.encode(
            {
                "iss": self.client_id,
                "sub": self.client_id,
                "aud": self.token_url,
                "jti": str(uuid4()),
                "exp": int(time.time()) + 240,
            },
            self.private_key,
            algorithm="RS384",
            headers={"kid": self.key_id} if self.key_id else None,
        )
        payload = {
            "grant_type": "client_credentials",
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": assertion,
        }
        if self.scope:
            payload["scope"] = self.scope

        response = requests.post(
            self.token_url,
            data=payload,
            timeout=self.timeout_seconds,
            allow_redirects=False,
        )
        if 300 <= response.status_code < 400:
            raise RuntimeError("Token endpoint returned an unexpected redirect")
        response.raise_for_status()

        body = response.json()
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise ValueError("Token response did not contain an access_token")
        if str(body.get("token_type", "Bearer")).lower() != "bearer":
            raise ValueError("Token response is not a Bearer token")

        expiry = float(body["expires_in"]) if body.get("expires_in") is not None else None
        self._access_token = token
        self._expires_at = (
            time.monotonic() + max(0.0, expiry - min(30.0, expiry / 10.0))
            if expiry is not None
            else float("inf")
        )

    def _token(self, rejected_token: str | None = None) -> str:
        with self._lock:
            if (
                not self._access_token
                or time.monotonic() >= self._expires_at
                or (rejected_token is not None and self._access_token == rejected_token)
            ):
                self._fetch_new_token()
            assert self._access_token is not None
            return self._access_token

    def make_request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        """Perform an authenticated, read-only GET request within configured endpoints."""
        if method.upper() != "GET":
            raise ValueError("Clinical requests are restricted to read-only GET")
        parsed, base = urlparse(url), urlparse(self.fhir_base)
        in_fhir = (parsed.scheme, parsed.netloc) == (base.scheme, base.netloc) and (
            parsed.path == base.path or parsed.path.startswith(base.path + "/")
        )
        census = urlparse(self.census_url) if self.census_url else None
        in_census = census is not None and (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
        ) == (census.scheme, census.netloc, census.path)
        if not (in_fhir or in_census):
            raise ValueError(
                "Request URL is outside the configured FHIR base and census endpoint"
            )

        kwargs = dict(kwargs)
        headers = dict(kwargs.pop("headers", {}))
        kwargs["allow_redirects"] = False
        kwargs.setdefault("timeout", self.timeout_seconds)

        token = self._token()
        for attempt in range(2):
            response = requests.request(
                "GET",
                url,
                headers={**headers, "Authorization": f"Bearer {token}"},
                **kwargs,
            )
            if 300 <= response.status_code < 400:
                raise RuntimeError("FHIR resource request returned an unexpected redirect")
            if response.status_code != 401 or attempt:
                return response
            token = self._token(rejected_token=token)
        raise AssertionError("Unreachable request state")


class _HTMLTextExtractor(HTMLParser):
    """Minimal HTML-to-text converter for Epic clinical note bodies."""

    _block_tags = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._block_tags:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def text(self) -> str:
        lines = [" ".join(line.split()) for line in "".join(self._parts).splitlines()]
        return "\n".join(line for line in lines if line)


def html_to_text(raw_html: str) -> str:
    """Convert an HTML note body to readable plain text."""
    parser = _HTMLTextExtractor()
    parser.feed(raw_html)
    return parser.text()


class EpicAPI:
    """High-level read-only FHIR R4 and Epic census helper with pagination."""

    def __init__(
        self,
        client: OAuth2Client,
        *,
        fhir_base: str,
        census_base: str | None = None,
        csn_system: str | None = None,
        timeout_seconds: int = 90,
    ) -> None:
        self.client = client
        self.fhir_base = fhir_base.rstrip("/")
        self.census_base = census_base.rstrip("/") if census_base else None
        self.csn_system = csn_system
        self.timeout_seconds = timeout_seconds

    def get_json(
        self, url: str, *, accept: str = "application/fhir+json"
    ) -> dict[str, Any]:
        """GET a JSON resource and raise on non-2xx HTTP status."""
        response = self.client.make_request(
            "GET", url, headers={"Accept": accept}, timeout=self.timeout_seconds
        )
        response.raise_for_status()
        return response.json()

    def get_metadata(self) -> dict[str, Any]:
        """Read the FHIR server CapabilityStatement (/metadata)."""
        return self.get_json(f"{self.fhir_base}/metadata")

    def fhir_search(
        self,
        resource_type: str,
        params: Mapping[str, Any],
        *,
        issues: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Search a FHIR resource across all pages and collect any OperationOutcome issues."""
        query = urlencode(dict(params), doseq=True)
        url = f"{self.fhir_base}/{resource_type}?{query}"
        resources: list[dict[str, Any]] = []
        seen_urls: set[str] = set()

        while url:
            if url in seen_urls:
                break
            seen_urls.add(url)
            bundle = self.get_json(url)
            for entry in bundle.get("entry", []):
                resource = entry.get("resource", {})
                if resource.get("resourceType") == "OperationOutcome":
                    if issues is not None:
                        issues.extend(resource.get("issue", []))
                elif resource.get("resourceType") == resource_type:
                    resources.append(resource)
            next_url = next(
                (
                    link.get("url")
                    for link in bundle.get("link", [])
                    if link.get("relation") == "next"
                ),
                None,
            )
            url = urljoin(f"{self.fhir_base}/", next_url) if next_url else ""

        return resources

    # -- Identity & Census --------------------------------------------------

    def resolve_patient(
        self, mrn: str, *, mrn_system: str | None = None
    ) -> dict[str, Any]:
        """Resolve an MRN to a single FHIR Patient resource."""
        identifier = f"{mrn_system}|{mrn}" if mrn_system else str(mrn)
        candidates = self.fhir_search(
            "Patient", {"identifier": identifier, "_count": "100"}
        )
        exact = [
            p
            for p in candidates
            if any(
                str(i.get("value")) == str(mrn)
                and (mrn_system is None or i.get("system") == mrn_system)
                for i in p.get("identifier", [])
            )
        ]
        matches = exact or (candidates if len(candidates) == 1 else [])
        if len(matches) != 1:
            raise LookupError(f"Expected 1 Patient for MRN {mrn}; found {len(matches)}")
        return matches[0]

    def resolve_encounter(self, patient_id: str, csn: str) -> dict[str, Any]:
        """Resolve a patient FHIR ID + CSN to a single FHIR Encounter resource."""
        identifier = f"{self.csn_system}|{csn}" if self.csn_system else str(csn)
        candidates = self.fhir_search(
            "Encounter",
            {
                "patient": patient_id,
                "identifier": identifier,
                "_count": "100",
            },
        )
        exact = [
            e
            for e in candidates
            if any(
                str(i.get("value")) == str(csn)
                and (self.csn_system is None or i.get("system") == self.csn_system)
                for i in e.get("identifier", [])
            )
        ]
        matches = exact or (candidates if len(candidates) == 1 else [])
        if len(matches) != 1:
            raise LookupError(
                f"Expected 1 Encounter for CSN {csn}; found {len(matches)}"
            )
        return matches[0]

    def get_unit_census(
        self, unit_id: str, *, unit_id_type: str = "Internal"
    ) -> dict[str, Any]:
        """Fetch current bedded patients on an inpatient unit via GetCensusByUnit3."""
        if not self.census_base:
            raise ValueError("Set EPIC_CENSUS_BASE to use get_unit_census()")
        query = urlencode({"UnitID": str(unit_id), "UnitIDType": unit_id_type})
        url = f"{self.census_base}{CENSUS_RESOURCE_PATH}?{query}"
        return self.get_json(url, accept="application/json")

    # -- Common Clinical Resources ------------------------------------------

    def get_labs(
        self,
        patient_id: str,
        encounter_id: str | None = None,
        *,
        issues: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Search laboratory Observations for a patient (optionally scoped to an encounter)."""
        params: dict[str, Any] = {
            "patient": patient_id,
            "category": "laboratory",
            "_count": "100",
        }
        if encounter_id:
            params["encounter"] = encounter_id
        return self.fhir_search("Observation", params, issues=issues)

    def get_vitals(
        self,
        patient_id: str,
        encounter_id: str | None = None,
        *,
        issues: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Search vital-signs Observations for a patient (optionally scoped to an encounter)."""
        params: dict[str, Any] = {
            "patient": patient_id,
            "category": "vital-signs",
            "_count": "100",
        }
        if encounter_id:
            params["encounter"] = encounter_id
        return self.fhir_search("Observation", params, issues=issues)

    def get_medications(
        self,
        patient_id: str,
        encounter_id: str | None = None,
        *,
        issues: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Search MedicationRequest orders for a patient/encounter."""
        params: dict[str, Any] = {"patient": patient_id, "_count": "100"}
        if encounter_id:
            params["encounter"] = encounter_id
        return self.fhir_search("MedicationRequest", params, issues=issues)

    def get_diagnostic_reports(
        self,
        patient_id: str,
        encounter_id: str | None = None,
        *,
        issues: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Search DiagnosticReports (labs, radiology, cardiology, etc.) for a patient/encounter."""
        params: dict[str, Any] = {"patient": patient_id, "_count": "100"}
        if encounter_id:
            params["encounter"] = encounter_id
        return self.fhir_search("DiagnosticReport", params, issues=issues)

    def get_orders(
        self,
        patient_id: str,
        encounter_id: str | None = None,
        *,
        issues: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Search non-medication ServiceRequest orders for a patient/encounter."""
        params: dict[str, Any] = {"patient": patient_id, "_count": "100"}
        if encounter_id:
            params["encounter"] = encounter_id
        return self.fhir_search("ServiceRequest", params, issues=issues)

    def get_procedures(
        self,
        patient_id: str,
        encounter_id: str | None = None,
        *,
        issues: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Search completed Procedure orders (103693007) and surgeries (387713003)."""
        results: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for category in ("103693007", "387713003"):
            params: dict[str, Any] = {
                "patient": patient_id,
                "category": category,
                "_count": "100",
            }
            if encounter_id:
                params["encounter"] = encounter_id
            for proc in self.fhir_search("Procedure", params, issues=issues):
                proc_id = proc.get("id")
                if proc_id and proc_id in seen_ids:
                    continue
                if proc_id:
                    seen_ids.add(proc_id)
                results.append(proc)
        return results

    def get_conditions(
        self,
        patient_id: str,
        *,
        encounter_id: str | None = None,
        category: str | None = None,
        issues: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Search Condition resources (problem list, encounter diagnoses, etc.)."""
        params: dict[str, Any] = {"patient": patient_id, "_count": "100"}
        if encounter_id:
            params["encounter"] = encounter_id
        if category:
            params["category"] = category
        return self.fhir_search("Condition", params, issues=issues)

    def get_binary_text(self, binary_ref: str) -> str | None:
        """Read a FHIR Binary resource and decode text/plain or text/html content."""
        url = urljoin(f"{self.fhir_base}/", binary_ref.lstrip("/"))
        binary = self.get_json(url)
        encoded = binary.get("data")
        if not encoded:
            return None
        content_type = binary.get("contentType", "").split(";", 1)[0].strip()
        if content_type not in {"text/html", "text/plain"}:
            return None
        raw = b64decode(encoded).decode("utf-8", errors="replace")
        return html_to_text(raw) if content_type == "text/html" else raw

    def get_notes(
        self,
        patient_id: str,
        *,
        encounter_id: str | None = None,
        include_body: bool = False,
        issues: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Search clinical-note DocumentReferences and optionally fetch decoded Binary text."""
        docs = self.fhir_search(
            "DocumentReference",
            {"patient": patient_id, "category": "clinical-note", "_count": "100"},
            issues=issues,
        )
        if encounter_id:
            docs = [
                d
                for d in docs
                if any(
                    (ref.get("reference") or "").rstrip("/").rsplit("/", 1)[-1]
                    == encounter_id
                    for ref in d.get("context", {}).get("encounter", [])
                )
            ]

        summaries: list[dict[str, Any]] = []
        for doc in docs:
            attachments = [
                c.get("attachment", {}) for c in doc.get("content", [])
            ]
            pref = {"text/html": 0, "text/plain": 1, "text/rtf": 2}
            attachments.sort(key=lambda a: pref.get(a.get("contentType"), 99))
            binary_ref = next(
                (
                    a["url"]
                    for a in attachments
                    if "Binary/" in (a.get("url") or "")
                ),
                None,
            )
            note_type = (doc.get("type") or {}).get("text") or next(
                (
                    c.get("display") or c.get("code")
                    for c in (doc.get("type") or {}).get("coding", [])
                ),
                None,
            )
            summaries.append(
                {
                    "id": doc.get("id"),
                    "date": doc.get("date"),
                    "type": note_type,
                    "authors": [a.get("display") for a in doc.get("author", [])],
                    "binary_ref": binary_ref,
                    "text": (
                        self.get_binary_text(binary_ref)
                        if include_body and binary_ref
                        else None
                    ),
                }
            )
        return summaries


def init_epic_api() -> EpicAPI:
    """Initialize an EpicAPI client from EPIC_* environment variables.

    Required: EPIC_CLIENT_ID, EPIC_PRIVATE_KEY_PATH, EPIC_TOKEN_URL, EPIC_FHIR_BASE.
    Optional: EPIC_KEY_ID, EPIC_CSN_SYSTEM, EPIC_CENSUS_BASE, EPIC_SCOPE.
    """
    client_id = os.environ["EPIC_CLIENT_ID"]
    private_key = Path(os.environ["EPIC_PRIVATE_KEY_PATH"]).read_text(encoding="utf-8")
    token_url = os.environ["EPIC_TOKEN_URL"]
    fhir_base = os.environ["EPIC_FHIR_BASE"]
    census_base = os.environ.get("EPIC_CENSUS_BASE")
    client = OAuth2Client(
        client_id=client_id,
        private_key=private_key,
        token_url=token_url,
        fhir_base=fhir_base,
        census_base=census_base,
        key_id=os.environ.get("EPIC_KEY_ID"),
        scope=os.environ.get("EPIC_SCOPE"),
    )
    return EpicAPI(
        client,
        fhir_base=fhir_base,
        census_base=census_base,
        csn_system=os.environ.get("EPIC_CSN_SYSTEM"),
    )


# ---------------------------------------------------------------------------
# Legacy Basic Auth Helpers (preserved for backwards compatibility)
# ---------------------------------------------------------------------------

if load_dotenv is not None:
    load_dotenv("tds_ds_env_vars.sh")
    load_dotenv("env_vars.sh")


def get_patient_identifiers(identifier: str, identifier_type: str = "SHCMRN") -> dict:
    """Return a mapping of identifier type to value for a patient (legacy Basic Auth)."""
    resp = requests.get(
        f"{os.environ['EPIC_ENV']}api/epic/2010/Common/Patient/GETPATIENTIDENTIFIERS/Patient/Identifiers",
        params={"PatientID": identifier, "PatientIDType": identifier_type},
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Epic-Client-ID": os.environ["EPIC_CLIENT_ID"],
        },
        auth=HTTPBasicAuth(os.environ["secretID"], os.environ["secretpass"]),
        timeout=30,
    )
    data = resp.json()
    return {item["IDType"]: item["ID"] for item in data.get("Identifiers", [])}


def get_binary(binary_url):
    """Download binary content (legacy Basic Auth)."""
    resp = requests.get(
        f"{os.environ['EPIC_ENV']}api/FHIR/R4/{binary_url}",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Epic-Client-ID": os.environ["EPIC_CLIENT_ID"],
        },
        auth=HTTPBasicAuth(os.environ["secretID"], os.environ["secretpass"]),
        timeout=30,
    )
    return resp


def format_datetime_for_filename(date_str):
    """Convert datetime string to filename format: 2025-08-25-12-48-58."""
    dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    return dt.strftime("%Y-%m-%d-%H-%M-%S")


def get_discharge_summaries(patient_fhir_id, start_date=None, end_date=None):
    """Get discharge summaries for a patient (legacy Basic Auth)."""
    url = f"{os.environ['EPIC_ENV']}api/FHIR/R4/DocumentReference"
    params = {
        "patient": patient_fhir_id,
        "type": "http://loinc.org|18842-5",  # Discharge summary
        "docstatus": "final",  # Only final documents
    }

    date_params = []
    if start_date:
        date_params.append(f"ge{start_date}")
    if end_date:
        date_params.append(f"le{end_date}")

    if date_params:
        params["date"] = date_params

    resp = requests.get(
        url,
        params=params,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Epic-Client-ID": os.environ["EPIC_CLIENT_ID"],
            "Accept": "application/json",
        },
        auth=HTTPBasicAuth(os.environ["secretID"], os.environ["secretpass"]),
        timeout=30,
    )
    return resp.json()


def extract_documents(fhir_response, doc_type="text/html"):
    """Extract document info from FHIR response."""
    documents = []
    if "entry" in fhir_response:
        for entry in fhir_response["entry"]:
            resource = entry["resource"]
            date = resource.get("date", "unknown_date")

            if "content" in resource:
                for content in resource["content"]:
                    if "attachment" in content:
                        attachment = content["attachment"]
                        if "url" in attachment and attachment["url"].startswith("Binary/"):
                            if attachment["contentType"] == doc_type:
                                documents.append(
                                    {"url": attachment["url"], "date": date}
                                )
    return documents


def download_discharge_summaries(
    mrn,
    save_directory="dc_summaries",
    start_date=None,
    end_date=None,
    doc_type="text/html",
):
    """Download discharge summaries for a patient and save them as HTML/RTF files.

    Filename format: ``{mrn}_{datetime_str}.html`` where ``datetime_str`` is the
    chart closure timestamp (electronic signature time).
    """
    os.makedirs(save_directory, exist_ok=True)
    patient_fhir_id = get_patient_identifiers(mrn)["FHIR"]
    fhir_response = get_discharge_summaries(patient_fhir_id, start_date, end_date)
    documents = extract_documents(fhir_response, doc_type)
    print(f"Found {len(documents)} discharge summaries")

    for i, doc in enumerate(documents):
        print(f"Downloading {i + 1}/{len(documents)}: {doc['date']}")
        binary_resp = get_binary(doc["url"])
        datetime_str = format_datetime_for_filename(doc["date"])
        filename = f"{mrn}_{datetime_str}.html"
        with open(f"{save_directory}/{filename}", "wb") as f:
            f.write(binary_resp.content)
        print(f"Saved: {filename}")

    return fhir_response


def get_cv_cath_reports(patient_fhir_id, start_date=None, end_date=None):
    """Get CV Cath Procedure reports for a patient from DocumentReference (legacy Basic Auth)."""
    url = f"{os.environ['EPIC_ENV']}api/FHIR/R4/DocumentReference"
    params = {"patient": patient_fhir_id}

    date_params = []
    if start_date:
        date_params.append(f"ge{start_date}")
    if end_date:
        date_params.append(f"le{end_date}")

    if date_params:
        params["date"] = date_params

    resp = requests.get(
        url,
        params=params,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Epic-Client-ID": os.environ["EPIC_CLIENT_ID"],
            "Accept": "application/json",
        },
        auth=HTTPBasicAuth(os.environ["secretID"], os.environ["secretpass"]),
        timeout=30,
    )
    return resp.json()


def extract_cv_cath_pdfs(fhir_response):
    """Extract CV Cath Procedure PDF documents from DocumentReference FHIR response."""
    documents = []

    if "entry" in fhir_response:
        for entry in fhir_response["entry"]:
            resource = entry["resource"]
            description = resource.get("description", "")

            if "cath" in description.lower() and "procedure" in description.lower():
                date = resource.get("date", "unknown_date")
                if "content" in resource:
                    for content in resource["content"]:
                        if "attachment" in content:
                            attachment = content["attachment"]
                            content_type = attachment.get("contentType", "")
                            if content_type == "application/pdf" and "url" in attachment:
                                documents.append(
                                    {
                                        "url": attachment["url"],
                                        "date": date,
                                        "description": description,
                                    }
                                )
    return documents


def download_cv_cath_reports(
    mrn, save_directory="cv_cath", start_date=None, end_date=None
):
    """Download CV Cath Procedure PDF reports for a patient."""
    os.makedirs(save_directory, exist_ok=True)
    patient_fhir_id = get_patient_identifiers(mrn)["FHIR"]
    fhir_response = get_cv_cath_reports(patient_fhir_id, start_date, end_date)
    documents = extract_cv_cath_pdfs(fhir_response)
    print(f"Found {len(documents)} CV Cath Procedure reports")

    for i, doc in enumerate(documents):
        print(f"Downloading {i + 1}/{len(documents)}: {doc['date']}")
        binary_resp = get_binary(doc["url"])
        datetime_str = format_datetime_for_filename(doc["date"])
        filename = f"{mrn}_{datetime_str}.pdf"
        with open(f"{save_directory}/{filename}", "wb") as f:
            f.write(binary_resp.content)
        print(f"Saved: {filename}")

    return fhir_response
