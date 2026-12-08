# Quick Start: Stanford Health Care FHIR API

A short, readable guide to calling **Epic FHIR R4** (and Epic Vendor Services) APIs at Stanford Health Care from Python.

> **🚨 Public Repo Notice:** Do **not** commit PHI, real MRNs/CSNs, private keys, client credentials, or internal URLs to this repository.

## Contents

1. [How to Initialize a FHIR Call](#1-how-to-initialize-a-fhir-call)
2. [Common FHIR APIs](#2-common-fhir-apis)
3. [How to Check Which FHIR APIs We Have Permissions For](#3-how-to-check-which-fhir-apis-we-have-permissions-for)
4. [Recommended AI Coding-Agent Skills](#4-recommended-ai-coding-agent-skills)

---

## 1. How to Initialize a FHIR Call

Our current FHIR workflow uses **Backend OAuth 2.0** (a client ID + local RSA private key). You don't need to build tokens manually — [`fhir_fun.py`](./fhir_fun.py) handles signing, token caching, refresh, and pagination for you.

### Setup (3 steps)

1. **Connect to Stanford VPN** in **Full Traffic (non-split-tunnel)** mode ([UIT VPN guide](https://uit.stanford.edu/service/vpn)).
2. **Install Python dependencies** (Python 3.10+):
   ```bash
   pip install requests "PyJWT[crypto]"
   ```
3. **Set your environment variables** (keep them local — **ask a current lab member for the actual Stanford URLs, client ID, and private key** due to sensitive information):
   ```bash
   export EPIC_CLIENT_ID="YOUR_CLIENT_ID"
   export EPIC_PRIVATE_KEY_PATH="/path/to/privatekey.pem"
   export EPIC_TOKEN_URL="https://<ask-lab-member>/oauth2/token"
   export EPIC_FHIR_BASE="https://<ask-lab-member>/api/FHIR/R4"
   # Optional (ask a current lab member if needed):
   # export EPIC_KEY_ID="YOUR_KEY_ID"
   # export EPIC_CSN_SYSTEM="urn:oid:<ask-lab-member>"
   # export EPIC_CENSUS_BASE="https://<ask-lab-member>/Access/Patient"
   ```

### Initialize and Make Your First Call

```python
from fhir_fun import init_epic_api

api = init_epic_api()  # reads the EPIC_* env vars and handles OAuth automatically

# 1. Look up a patient's FHIR ID from their MRN
patient = api.resolve_patient(mrn="1234567")

# 2. Look up a specific visit's FHIR Encounter ID from its CSN
encounter = api.resolve_encounter(patient_id=patient["id"], csn="987654321")

# 3. Query clinical data for that visit
labs = api.get_labs(patient_id=patient["id"], encounter_id=encounter["id"])
print(f"Retrieved {len(labs)} lab observations")
```

> **Legacy Basic Auth note:** Older scripts using `env_vars.sh` (e.g., `download_discharge_summaries`, `download_cv_cath_reports`) still work and are kept at the bottom of [`fhir_fun.py`](./fhir_fun.py). Ask *Jonathan* for approval and *Ruoqi*, *François*, or *Fateme* via `SECURE:email` if you need `env_vars.sh` for a legacy workflow.

---

## 2. Common FHIR APIs

In FHIR, almost every clinical query needs the patient's **FHIR Patient ID** (from `Patient`), and visit-specific queries also need the **FHIR Encounter ID** (from `Encounter`).

### Step 1: IDs & Unit Rosters

| Resource / API | What it does |
| --- | --- |
| **`Patient`** | Convert an **MRN** into a FHIR `Patient` ID and demographics. |
| **`Encounter`** | Convert a **CSN** into a FHIR `Encounter` ID (visit dates, class, status). |
| **`GetCensusByUnit3`** *(Epic Vendor Services)* | List all currently bedded patients (with MRN & CSN) on an inpatient unit. Useful when you start from a unit/floor instead of a patient list. |

### Step 2: Common Clinical Resources

| FHIR Resource | What it gives you | Practical tip |
| --- | --- | --- |
| **`DocumentReference` + `Binary`** | Clinical notes (progress notes, discharge summaries, procedure PDFs) | `DocumentReference` returns metadata + a `Binary/` link; fetch `Binary` for the actual note text (HTML/plain text) or PDF. Filter by encounter if you only want one visit. |
| **`Observation`** *(category: `laboratory`)* | Lab results, units, flags, and reference ranges | Main source for inpatient/outpatient lab values. |
| **`Observation`** *(category: `vital-signs`)* | Standard vitals (BP, HR, Temp, RR, SpO2, weight) | **Gotcha:** FiO2 (`3150-0`) and O2 flow (`3151-8`) are stored under `survey`, not `vital-signs`! |
| **`Observation`** *(category: `survey` / `smartdata`)* | Flowsheet assessments, respiratory oxygen settings, and SmartData Elements (SDE) | SmartData timestamps reflect documentation time rather than measurement time. |
| **`DiagnosticReport`** | Radiology, cardiology, pathology, and lab report summaries | Contains report metadata and links to result observations or text attachments. |
| **`MedicationRequest`** | Medication orders and dosing instructions | Represents **orders**, not MAR administration records (`MedicationAdministration`). |
| **`ServiceRequest`** | Non-medication orders (labs, imaging, consults, nursing) | Represents orders placed, not proof that the order was completed. |
| **`Procedure`** | Completed order procedures and surgical logs | Covers performed procedures (categories `103693007` for orders, `387713003` for surgeries). |
| **`Condition`** | Problem list and encounter diagnoses | Can filter by `problem-list-item` or `encounter-diagnosis`. |

### Quick Python Example

```python
from fhir_fun import init_epic_api

api = init_epic_api()
pid = api.resolve_patient(mrn="1234567")["id"]
eid = api.resolve_encounter(patient_id=pid, csn="987654321")["id"]

labs = api.get_labs(pid, eid)
vitals = api.get_vitals(pid, eid)
meds = api.get_medications(pid, eid)
reports = api.get_diagnostic_reports(pid, eid)
orders = api.get_orders(pid, eid)
procedures = api.get_procedures(pid, eid)
conditions = api.get_conditions(pid, encounter_id=eid)
notes = api.get_notes(pid, encounter_id=eid, include_body=True)
```

### Three Quick Gotchas to Remember

1. **Always paginate:** Epic splits large results across multiple pages (`EpicAPI.fhir_search()` in `fhir_fun.py` follows all pages automatically).
2. **`Search` permission ≠ `Read` permission:** Being able to search `DiagnosticReport` or `Observation` does not automatically mean direct `Read` calls are enabled on our app.
3. **Watch for partial results:** A search can succeed while omitting a sub-category that isn't enabled on our app — double-check our enabled sub-APIs in Section 3.

---

## 3. How to Check Which FHIR APIs We Have Permissions For

Open our registered app configuration page on **Epic Vendor Services**:

👉 **[https://vendorservices.epic.com/Developer/Edit?appId=53906&returnTitle=4](https://vendorservices.epic.com/Developer/Edit?appId=53906&returnTitle=4)**

- Log in with your Epic Vendor Services account (if you don't have access to `appId=53906`, ask a current lab member with access).
- Under the app's **APIs** list, you can see every **FHIR R4 API** and **Epic Interconnect API** (such as `GetCensusByUnit3`) currently enabled for our app.
- Note that Epic grants permissions at a granular level (`Search`, `Read`, and subtypes like *Clinical Notes* vs *Labs* are enabled separately).
- **Need an API that isn't enabled yet?** Find its exact Epic API name on [vendorservices.epic.com/Sandbox/Index](https://vendorservices.epic.com/Sandbox/Index), [fhir.epic.com/Sandbox](https://fhir.epic.com/Sandbox), or via the skills below, then request to have it added to `appId=53906`.

---

## 4. Recommended AI Coding-Agent Skills

If you use **Claude Code** or **Codex** to build FHIR scripts, install our lab's **Epic API skills** from our private repo:

👉 **[`HealthRex/CDSS-private/EPIC-Api-Onboarding/fhir_vendor_api_skills`](https://github.com/HealthRex/CDSS-private/tree/main/EPIC-Api-Onboarding/fhir_vendor_api_skills)**

### Why They Are Worth Installing

Epic has nearly **2,000 APIs** across FHIR R4 and Interconnect web services, and searching the web docs by hand is slow. With these skills installed, your coding agent searches a structured local index in seconds and pulls exact URL templates, parameters, error codes, and sample responses — without guessing nonexistent endpoints.

### Included Skills

| Zip File | What's inside |
| --- | --- |
| **`epic-fhir-r4-api-reference.zip`** | All **465 Epic FHIR R4 APIs** (62 resource groups) + shared `FHIR_ERRORS.md` |
| **`epic-vendor-services-api-index.zip`** | All **1,962 Epic Vendor Services APIs** (52 categories), including non-FHIR Interconnect APIs like `GetCensusByUnit3` |

### How to Install & Use

> **⚠️ Internal Use Only:** Epic's API specs are licensed for internal health-system development only — **do not upload these skill files to public GitHub repos.** If you don't have access to `HealthRex/CDSS-private`, ask a current lab member.

1. Download and unzip the files from [`fhir_vendor_api_skills`](https://github.com/HealthRex/CDSS-private/tree/main/EPIC-Api-Onboarding/fhir_vendor_api_skills) into `~/.claude/skills/` (Claude Code) and/or `~/.codex/skills/` (Codex).
2. Try prompts like:
   - *"Use `epic-fhir-r4-api-reference` to check how to query SmartData Observations in Epic and show a sample response."*
   - *"Use `epic-vendor-services-api-index` to find which Epic API lists bedded patients on an inpatient unit."*

---

## Contributing

PRs and verified endpoint examples are welcome! Add reusable helpers to [`fhir_fun.py`](./fhir_fun.py) and keep `README.md` concise. **Never include PHI, credentials, or internal URLs.**
