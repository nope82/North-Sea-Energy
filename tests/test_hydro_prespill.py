import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import guardrails
import hydro_pipeline


class HydroPrespillTests(unittest.TestCase):
    def build_inflow(self, values, storage_mwh=16000.4, initial_fraction=None, bounds=None):
        capacity = pd.DataFrame([{
            "asset": "LV00_Hydro_Pondage",
            "node": "LV00",
            "hydro": "pondage",
            "inflow_code": "HPI",
            "capacity_mw": 30.0,
            "capacity_storage_mwh": storage_mwh,
        }])
        with (
            patch.object(hydro_pipeline, "_read_inflow_hourly", return_value=pd.Series(values)),
            patch.object(hydro_pipeline, "_initial_level_frac", return_value=initial_fraction),
            patch.object(hydro_pipeline, "_read_level_bounds_hourly", return_value=bounds),
            patch.object(hydro_pipeline.config, "ENABLE_HYDRO_LEVEL_BOUNDS", bounds is not None),
            patch.object(hydro_pipeline.config, "note_assumption"),
            patch.object(hydro_pipeline.config, "note_approximation"),
        ):
            _, profiles, milestones = hydro_pipeline.build_hydro_profiles(capacity, 2050)
        return profiles, milestones["LV00_Hydro_Pondage"]["storage_inflows"]

    def test_varying_high_inflow_preserves_turbine_throughput(self):
        values = np.concatenate((np.full(4380, 72.0), np.full(4380, 742.0)))
        profiles, retained = self.build_inflow(values)
        self.assertAlmostEqual(retained, 30.0 * 0.99 * 8760, places=2)
        self.assertEqual(len(profiles), 8760)

    def test_small_annual_surplus_is_spilled_in_a_cyclic_year(self):
        values = np.full(8760, 30.0 * 0.99 + 0.001)
        _, retained = self.build_inflow(values)
        self.assertAlmostEqual(retained, 30.0 * 0.99 * 8760, places=2)

    def test_dry_period_uses_only_available_storage(self):
        values = np.concatenate((np.full(4380, 100.0), np.zeros(4380)))
        for offset in (0, 4380):
            with self.subTest(offset=offset):
                _, retained = self.build_inflow(np.roll(values, offset), storage_mwh=1000.0)
                self.assertAlmostEqual(retained, 30.0 * 0.99 * 4380 + 1000.0 * 0.99, places=2)

    def test_falling_ceiling_spills_earlier_without_negative_inflow(self):
        values = np.full(8760, 100.0)
        lower = pd.Series(np.zeros(8760))
        upper = pd.Series(np.concatenate((np.ones(168), np.full(8760 - 168, 0.1))))
        profiles, retained = self.build_inflow(
            values, storage_mwh=1000.0, initial_fraction=0.8, bounds=(lower, upper))
        inflow = profiles[profiles.profile_name.eq("LV00_Hydro_Pondage_inflow")].value * retained
        self.assertTrue((inflow >= 0).all())
        self.assertTrue((inflow <= values + 0.01).all())
        level = 800.0
        for timestep, value in enumerate(inflow):
            level = max(0.0, level + value - 30.0 * 0.99)
            self.assertLessEqual(level, upper.iloc[timestep] * 1000.0 + 0.01)

    def test_impossible_floor_and_later_ceiling_fails_clearly(self):
        values = np.full(8760, 100.0)
        lower = pd.Series(np.concatenate((np.full(168, 0.5), np.zeros(8760 - 168))))
        upper = pd.Series(np.concatenate((np.ones(168), np.full(8760 - 168, 0.1))))
        with self.assertRaisesRegex(ValueError, "reservoir floor makes the later ceiling unreachable"):
            self.build_inflow(
                values, storage_mwh=1000.0, initial_fraction=0.8, bounds=(lower, upper))

    def test_initial_level_requiring_stored_water_spill_fails_clearly(self):
        values = np.zeros(8760)
        lower = pd.Series(np.zeros(8760))
        upper = pd.Series(np.full(8760, 0.1))
        with self.assertRaisesRegex(ValueError, "cannot be reached by spilling available incoming water"):
            self.build_inflow(
                values, storage_mwh=1000.0, initial_fraction=0.8, bounds=(lower, upper))

    def test_cyclic_ceiling_looks_across_year_boundary(self):
        ceilings = np.array([0.0, 100.0, 100.0, 100.0])
        planned = hydro_pipeline._reachable_storage_ceilings(ceilings, 10.0, cyclic=True)
        np.testing.assert_array_equal(planned, [0.0, 30.0, 20.0, 10.0])

    def test_guardrail_rejects_negative_inflow_profiles(self):
        asset = "Test_Hydro_Reservoir"
        profile = asset + "_inflow"
        frames = {
            "asset": pd.DataFrame([{"asset": asset, "type": "storage", "capacity": 100.0,
                                    "capacity_storage_energy": 1000.0}]),
            "assets_profiles": pd.DataFrame([{"asset": asset, "profile_type": "inflows",
                                               "profile_name": profile}]),
            "profiles_rep_periods": pd.DataFrame([
                {"profile_name": profile, "timestep": 1, "value": -0.1},
                {"profile_name": profile, "timestep": 2, "value": 1.1},
            ]),
            "flow": pd.DataFrame(columns=["from_asset", "to_asset", "is_transport"]),
            "asset_milestone": pd.DataFrame([{"asset": asset, "storage_inflows": 10.0,
                                               "initial_storage_level": 0.5,
                                               "investable": False}]),
            "asset_both": pd.DataFrame([{"asset": asset, "initial_units": 1.0,
                                          "initial_storage_units": 1.0}]),
        }
        result = next(result for result in guardrails.check_inputs(frames) if result[0] == "G9")
        self.assertFalse(result[2])
        self.assertIn("negative inflow", result[3])
        self.assertIn(profile, result[3])


if __name__ == "__main__":
    unittest.main()