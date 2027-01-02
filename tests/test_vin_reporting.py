"""extract_did_map and vin_scan must not judge a log's vehicle without the van's VIN."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
VAN = "ZZZTESTVAN0000001"
OTHER = "ZZZTESTVAN0000002"
NO_EXPECTED = "verdict: no expected VIN (set OBD_VIN or pass one)  (distinct VINs: 1)"
UNSET = (None, "", "  \t ")


def decoded_line(timestamp, direction, text):
    return f"{timestamp} {direction}: {text.encode('ascii').hex().upper()}\n"


class VinReportingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "decoded.txt"
        self.out = Path(tmp.name) / "map.txt"
        self.log.write_text(
            decoded_line("10:00:00.000", "S", "ATSHDA40F1\r")
            + decoded_line("10:00:00.100", "S", "22F190\r")
            + decoded_line("10:00:00.200", "R", "62F190" + VAN.encode().hex().upper() + "\r>")
        )

    def run_tool(self, module, env_vin, *args):
        env = {k: v for k, v in os.environ.items() if k != "OBD_VIN"}
        if env_vin is not None:
            env["OBD_VIN"] = env_vin
        done = subprocess.run(
            [sys.executable, "-m", f"projects.ecu_mapping.{module}", str(self.log), *args],
            cwd=REPO, env=env, capture_output=True, text=True, timeout=60, check=True,
        )
        return done.stdout

    def heading(self, env_vin, *vin):
        self.run_tool("extract_did_map", env_vin, str(self.out), *vin)
        return self.out.read_text().splitlines()[:2]

    def verdict(self, env_vin, *vin):
        return self.run_tool("vin_scan", env_vin, *vin).strip().splitlines()[-1]

    def test_map_heading_claims_nothing_without_the_vans_vin(self):
        cases = [(env, args) for env in UNSET for args in ((), (VAN,), ("",))]
        for env, args in cases:
            with self.subTest(env=env, args=args):
                heading = "\n".join(self.heading(env, *args))
                self.assertIn("OBD_VIN", heading)
                self.assertNotIn("2022 ProMaster", heading)
                self.assertNotIn("not", heading.lower())

    def test_map_heading_for_the_van(self):
        for args in ((), (VAN,), (" ",)):
            with self.subTest(args=args):
                self.assertEqual(self.heading(VAN, *args), [
                    "# AlfaOBD 2022 ProMaster module/DID map (extrapolation)",
                    "# F190-identified VIN: ZZZTESTVAN0######   (2022 ProMaster — ground truth)",
                ])

    def test_map_heading_for_another_vehicle(self):
        self.assertEqual(self.heading(VAN, OTHER), [
            "# AlfaOBD reference module/DID map (extrapolation)",
            "# F190-identified VIN: ZZZTESTVAN0######   (NOT the 2022 ProMaster)",
        ])

    def test_scan_without_an_expected_vin_lists_vins_and_gives_no_verdict(self):
        for env in UNSET:
            for args in ((), ("",), ("  ",)):
                with self.subTest(env=env, args=args):
                    output = self.run_tool("vin_scan", env, *args)
                    self.assertIn(f"'{VAN}'", output)
                    self.assertNotIn("EXPECTED", output)
                    self.assertEqual(output.strip().splitlines()[-1], NO_EXPECTED)

    def test_scan_with_a_matching_vin(self):
        for env, args in ((VAN, ()), (None, (VAN,)), (VAN, ("",))):
            with self.subTest(env=env, args=args):
                self.assertEqual(self.verdict(env, *args),
                                 "verdict: ONLY the expected van  (distinct VINs: 1)")

    def test_scan_with_a_different_vin(self):
        for env, args in ((OTHER, ()), (None, (OTHER,))):
            with self.subTest(env=env, args=args):
                self.assertEqual(self.verdict(env, *args),
                                 "verdict: expected van ABSENT  (distinct VINs: 1)")


if __name__ == "__main__":
    unittest.main()
