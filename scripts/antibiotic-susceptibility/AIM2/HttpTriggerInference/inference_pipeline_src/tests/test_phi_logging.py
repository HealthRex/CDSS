"""
Offline tests: patient identifiers (MRN, FHIR id) and DOB must not appear in
INFO-or-higher log output or in the printed inference summary (issue #485).

No Epic / FHIR access is needed: every network call is stubbed.

Run with (needs fastapi, pydantic, uvicorn, requests, numpy, pandas, pytz,
xmltodict installed):
    cd AIM2/HttpTriggerInference/inference_pipeline_src
    python -m unittest tests.test_phi_logging -v
(Plain pytest collection walks up into HttpTriggerInference/__init__.py,
which needs the azure SDK, so unittest is the simplest runner here.)
"""
import io
import logging
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

_tests_dir = os.path.dirname(os.path.abspath(__file__))
_src_dir = os.path.dirname(_tests_dir)
_http_trigger_dir = os.path.dirname(_src_dir)
for _p in (_src_dir, _http_trigger_dir):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import api_server  # noqa: E402
from phi_logging import patient_ref  # noqa: E402
from inference_pipeline_src import inference_handler  # noqa: E402

# Fake identifiers, not real patients.
FAKE_MRN = "1136893801"
FAKE_FHIR_ID = "eXaMpLeFhIrId01"
FAKE_DOB = "1986-12-01"
SECRETS = (FAKE_MRN, FAKE_FHIR_ID, FAKE_DOB)


def _fake_epic(endpoint, params=None, timeout=30):
    if endpoint == "api/FHIR/R4/Patient":
        if params and params.get("identifier") == FAKE_MRN:
            return {"entry": [{"resource": {
                "id": FAKE_FHIR_ID, "gender": "female", "birthDate": FAKE_DOB}}]}
        return {"entry": []}
    if endpoint == f"api/FHIR/R4/Patient/{FAKE_FHIR_ID}":
        return {"id": FAKE_FHIR_ID, "gender": "female", "birthDate": FAKE_DOB}
    if endpoint == "api/FHIR/R4/Procedure":
        return {"entry": []}
    raise AssertionError(f"unexpected endpoint {endpoint}")


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def text(self, min_level):
        return "\n".join(
            self.format(r) for r in self.records if r.levelno >= min_level)


class PhiLoggingTestBase(unittest.TestCase):
    loggers = ()

    def setUp(self):
        self.cap = _Capture()
        self.cap.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        self._saved = []
        for lg in self.loggers:
            self._saved.append((lg, lg.level, lg.propagate))
            lg.addHandler(self.cap)
            lg.setLevel(logging.DEBUG)
            lg.propagate = False  # keep test output quiet

    def tearDown(self):
        for lg, level, propagate in self._saved:
            lg.removeHandler(self.cap)
            lg.setLevel(level)
            lg.propagate = propagate

    def assertNoPhi(self, text, where):
        for secret in SECRETS:
            self.assertNotIn(secret, text, f"{secret!r} leaked in {where}:\n{text}")


class PatientRefTest(unittest.TestCase):
    def test_ref_is_stable_and_hides_value(self):
        ref = patient_ref(FAKE_MRN)
        self.assertEqual(ref, patient_ref(FAKE_MRN))
        self.assertNotEqual(ref, patient_ref(FAKE_FHIR_ID))
        self.assertNotIn(FAKE_MRN, ref)
        self.assertTrue(ref.startswith("ref:"))

    def test_ref_of_missing_value(self):
        self.assertEqual(patient_ref(None), "ref:none")
        self.assertEqual(patient_ref(""), "ref:none")


class ApiServerLoggingTest(PhiLoggingTestBase):
    loggers = (api_server.logger,)

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            api_server.FHIRClient, "_make_request", side_effect=_fake_epic)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_get_patient_by_mrn_keeps_phi_out_of_info(self):
        data, fhir_id = api_server.FHIRClient().get_patient(FAKE_MRN)
        self.assertEqual(fhir_id, FAKE_FHIR_ID)
        self.assertEqual(data["DOB"], FAKE_DOB)  # data itself is unchanged
        self.assertNoPhi(self.cap.text(logging.INFO), "api_server INFO logs")
        self.assertIn(patient_ref(FAKE_MRN), self.cap.text(logging.INFO))
        # Full values are still available when DEBUG is enabled.
        debug = self.cap.text(logging.DEBUG)
        for secret in SECRETS:
            self.assertIn(secret, debug)

    def test_get_patient_by_fhir_id_keeps_phi_out_of_info(self):
        api_server.FHIRClient().get_patient(FAKE_FHIR_ID)
        self.assertNoPhi(self.cap.text(logging.INFO), "api_server INFO logs")

    def test_unknown_mrn_error_does_not_echo_mrn(self):
        with self.assertRaises(Exception) as ctx:
            api_server.FHIRClient().get_patient("9999999999")
        self.assertNotIn("9999999999", str(ctx.exception))

    def test_predict_endpoints_keep_phi_out_of_info(self):
        fake_result = {
            "scores": {"ciprofloxacin": 0.5},
            "features": {},
            "patient_data": {"fhir_id": FAKE_FHIR_ID, "gender": 0, "dob": FAKE_DOB},
            "parameters_used": {},
        }
        req = api_server.PredictRequest(patient_id=FAKE_MRN)
        with mock.patch.object(api_server, "run_inference", return_value=fake_result):
            api_server.predict(req)
            api_server.predict_with_details(req)
        self.assertNoPhi(self.cap.text(logging.INFO), "predict INFO logs")

    def test_printed_inference_summary_has_no_phi(self):
        result = {
            "scores": {"ciprofloxacin": 0.5, "ceftriaxone": None},
            "features": {"age": 40.0},
            "patient_data": {"fhir_id": FAKE_FHIR_ID, "gender": 0, "dob": FAKE_DOB},
            "parameters_used": {},
        }
        out = io.StringIO()
        with redirect_stdout(out):
            api_server.log_inference_results(FAKE_MRN, result)
        self.assertNoPhi(out.getvalue(), "printed inference summary")
        self.assertIn("gender: 0", out.getvalue())
        self.assertNoPhi(self.cap.text(logging.INFO), "api_server INFO logs")


class InferenceHandlerLoggingTest(PhiLoggingTestBase):
    loggers = (inference_handler.logger,)

    def setUp(self):
        super().setUp()
        feature_df = mock.MagicMock()
        feature_df.columns = ["a", "b"]
        feature_df.to_dict.return_value = [{"a": 1, "b": 2}]
        patches = [
            mock.patch.object(inference_handler.FHIRClient, "_make_request",
                              side_effect=_fake_epic),
            mock.patch.object(inference_handler, "FeatureEngineer"),
            mock.patch.object(inference_handler, "AntibioticModelInference"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        inference_handler.FeatureEngineer.return_value.generate_features.return_value = feature_df
        inference_handler.AntibioticModelInference.return_value.predict.return_value = {
            "ciprofloxacin": 0.5}

    def test_get_susceptibility_scores_keeps_phi_out_of_info(self):
        scores = inference_handler.get_susceptibility_scores(
            FAKE_FHIR_ID, api_prefix="https://example.invalid/")
        self.assertEqual(scores, {"ciprofloxacin": 0.5})
        self.assertNoPhi(self.cap.text(logging.INFO), "inference_handler INFO logs")
        debug = self.cap.text(logging.DEBUG)
        self.assertIn(FAKE_FHIR_ID, debug)
        self.assertIn(FAKE_DOB, debug)

    def test_get_susceptibility_scores_with_details_keeps_phi_out_of_info(self):
        inference_handler.get_susceptibility_scores_with_details(
            FAKE_FHIR_ID, api_prefix="https://example.invalid/")
        self.assertNoPhi(self.cap.text(logging.INFO), "inference_handler INFO logs")


if __name__ == "__main__":
    unittest.main()
