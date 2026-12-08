# Quick Start: Read-only FHIR API calls (Stanford Health Care)

> **Updated Guide:** This documentation has moved to **[README.md](./README.md)** so it renders directly when viewing `scripts/DevWorkshop/FHIR` on GitHub.

## Jump to a Section in [`README.md`](./README.md)

1. **[How to Initialize a FHIR Call](./README.md#1-how-to-initialize-a-fhir-call)** — VPN setup, core environment variables (get actual URLs/keys from a current lab member), and `init_epic_api()` in [`fhir_fun.py`](./fhir_fun.py).
2. **[Common FHIR APIs](./README.md#2-common-fhir-apis)** — `Patient`, `Encounter`, `GetCensusByUnit3`, `DocumentReference`/`Binary`, `Observation` (labs, vitals, respiratory/survey flowsheets, SmartData), `DiagnosticReport`, `MedicationRequest`, `ServiceRequest`, `Procedure`, and `Condition`.
3. **[How to Check Which FHIR APIs We Have Permissions For](./README.md#3-how-to-check-which-fhir-apis-we-have-permissions-for)** — Check our registered app at [Epic Vendor Services (`appId=53906`)](https://vendorservices.epic.com/Developer/Edit?appId=53906&returnTitle=4).
4. **[Recommended AI Coding-Agent Skills](./README.md#4-recommended-ai-coding-agent-skills)** — `epic-fhir-r4-api-reference` and `epic-vendor-services-api-index` (hosted in [`HealthRex/CDSS-private`](https://github.com/HealthRex/CDSS-private/tree/main/EPIC-Api-Onboarding/fhir_vendor_api_skills)).
