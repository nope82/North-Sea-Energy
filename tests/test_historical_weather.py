import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import numpy as np
import openpyxl
import pandas as pd

import config
import demand_pipeline
import heat_pipeline
import historical_weather
import hydro_pipeline
import orchestrator
import vre_pipeline


class HistoricalWeatherConfigTests(unittest.TestCase):
    def run_config(self, overrides, mock_paths=False):
        env = os.environ.copy()
        for key in (
            "TYNDP_HISTORICAL_WEATHER", "TYNDP_HISTORICAL_DEMAND_ROOT",
            "TYNDP_HISTORICAL_PECD_ROOT", "TYNDP_HISTORICAL_HYDRO_ROOT", "TYNDP_NINJA_PV_NL",
        ):
            env.pop(key, None)
        env.update(TYNDP_YEAR="2040", TYNDP_SCENARIO="NT", TYNDP_CORRECTIONS="baseline",
                   TULIPA_MODEL_MODE="dispatch_snapshot")
        env.update(overrides)
        body = (
            "import json, config; print(json.dumps({"
            "'year': config.HISTORICAL_WEATHER_YEAR, "
            "'output': config.OUTPUT_DIR.name, "
            "'intermediate': str(config.INTERMEDIATE_DIR.relative_to(config.REPO))}))"
        )
        script = ("from unittest.mock import patch\nwith patch('pathlib.Path.exists', return_value=True):\n " + body
                  if mock_paths else body)
        return subprocess.run([sys.executable, "-c", script], env=env,
                              capture_output=True, text=True, check=False)

    def test_default_does_not_change_the_output_or_intermediate_folder(self):
        result = self.run_config({})
        self.assertEqual(result.returncode, 0, result.stderr)
        values = json.loads(result.stdout)
        self.assertIsNone(values["year"])
        self.assertEqual(values["output"], "tulipa_input_north_sea_2026_2040_dispatch")
        self.assertEqual(values["intermediate"], "intermediate_2026")

    def test_historical_run_has_distinct_output_and_intermediate_folders(self):
        result = self.run_config({
            "TYNDP_HISTORICAL_WEATHER": "1995",
            "TYNDP_HISTORICAL_DEMAND_ROOT": "demand",
            "TYNDP_HISTORICAL_PECD_ROOT": "pecd",
            "TYNDP_HISTORICAL_HYDRO_ROOT": "hydro",
            "TYNDP_NINJA_PV_NL": "ninja.csv",
        }, mock_paths=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        values = json.loads(result.stdout)
        self.assertEqual(values["year"], 1995)
        self.assertEqual(values["output"], "tulipa_input_north_sea_2026_2040_dispatch_hw1995")
        self.assertEqual(Path(values["intermediate"]).parts,
                         ("intermediate_2026", values["output"] + "_baseline"))

    def test_invalid_year_and_missing_paths_fail(self):
        for year, message in (("1800", "between 1982 and 2016"),
                              ("1995", "Missing historical-weather settings")):
            with self.subTest(year=year):
                result = self.run_config({"TYNDP_HISTORICAL_WEATHER": year})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_missing_historical_files_fail_with_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.run_config({
                "TYNDP_HISTORICAL_WEATHER": "1995",
                "TYNDP_HISTORICAL_DEMAND_ROOT": str(root / "demand"),
                "TYNDP_HISTORICAL_PECD_ROOT": str(root / "pecd"),
                "TYNDP_HISTORICAL_HYDRO_ROOT": str(root / "hydro"),
                "TYNDP_NINJA_PV_NL": str(root / "ninja.csv"),
            })
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing historical-weather inputs", result.stderr)
        self.assertIn("ninja.csv", result.stderr)


class HistoricalWeatherProfileTests(unittest.TestCase):
    def setUp(self):
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.object(config, "HISTORICAL_WEATHER_YEAR", 1995))
        self.patches.enter_context(patch.object(config, "SELECTED_YEAR", 2040))
        self.patches.enter_context(patch.object(historical_weather, "_REPORT", []))
        self.patches.enter_context(patch.object(historical_weather, "_CACHE", {}))

    def test_hydro_uses_scaled_historical_inflow(self):
        data = pd.DataFrame({1: [10.0, 20.0], 2: [20.0, 40.0]})
        labels = pd.Series({1: "WS061", 2: "WS062"})
        historical = pd.DataFrame({1995: [1.0, 3.0], 1996: [3.0, 1.0]})
        with patch.object(historical_weather, "_hydro24", return_value=historical):
            result = historical_weather.hydro("NL00", "HRI", data, labels, np.array([10.0, 20.0]))
        np.testing.assert_allclose(result, [11.25, 33.75])
        self.assertIn("TYNDP 2024", historical_weather._REPORT[-1]["source"])

    def test_hydro_falls_back_when_historical_source_is_missing(self):
        original = np.array([10.0, 20.0])
        with patch.object(historical_weather, "_hydro24", return_value=None):
            result = historical_weather.hydro("NL00", "HRI", pd.DataFrame(), pd.Series(dtype=str), original)
        np.testing.assert_array_equal(result, original)
        self.assertEqual(historical_weather._REPORT[-1]["source"], "kept 2026")

    def test_wind_profile_uses_historical_weather_and_source_scale(self):
        data = pd.DataFrame({1: np.full(8760, 0.3), 2: np.full(8760, 0.5)})
        labels = pd.Series({1: "WS061", 2: "WS062"})
        history = pd.DataFrame({1995: np.full(8760, 0.1), 1996: np.full(8760, 0.3)})
        with patch.object(historical_weather, "_series24", return_value=(history, "test source")):
            result = historical_weather.vre(Path("IE00_CapacityFactors_Wind_Onshore_2040.csv"),
                                            data, labels, pd.Series(np.full(8760, 0.3)))
        self.assertEqual(len(result), 8760)
        np.testing.assert_allclose(result, 0.2, atol=1e-10)
        self.assertEqual(historical_weather._REPORT[-1]["source"], "test source IE00 1995")

    def test_ninja_first_available_year_keeps_its_first_hour(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ninja.csv"
            hours = pd.date_range("1982-01-01", periods=8760, freq="h")
            pd.DataFrame({"time": hours, "NL": np.full(8760, 0.25)}).to_csv(path, index=False)
            with patch.object(config, "NINJA_PV_NL", path, create=True):
                result = historical_weather._ninja_nl()
            self.assertIn(1982, result.columns)
            np.testing.assert_allclose(result[1982], 0.25)

    def test_ninja_leap_year_has_8760_hours(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ninja.csv"
            hours = pd.date_range("1984-01-01", "1985-01-01", freq="h", inclusive="left")
            pd.DataFrame({"time": hours, "NL": np.full(len(hours), 0.25)}).to_csv(path, index=False)
            with patch.object(config, "NINJA_PV_NL", path, create=True):
                result = historical_weather._ninja_nl()
            self.assertIn(1984, result.columns)
            self.assertEqual(len(result[1984]), 8760)
            np.testing.assert_allclose(result[1984], 0.25)

    def test_wind_falls_back_when_projected_weather_is_insufficient(self):
        projected = np.full(8760, np.nan)
        projected[:1000] = 0.4
        data = pd.DataFrame({1: projected})
        labels = pd.Series({1: "WS061"})
        original = pd.Series(projected).fillna(0.0)
        history = pd.DataFrame({1995: np.full(8760, 0.2)})
        with patch.object(historical_weather, "_series24", return_value=(history, "test source")):
            result = historical_weather.vre(Path("IE00_CapacityFactors_Wind_Onshore_2040.csv"),
                                            data, labels, original)
        np.testing.assert_array_equal(result, original)
        self.assertEqual(historical_weather._REPORT[-1]["source"], "kept 2026")

    def test_hydro_falls_back_when_projected_weather_is_insufficient(self):
        data = pd.DataFrame({1: [10.0, np.nan]})
        labels = pd.Series({1: "WS061"})
        original = np.array([10.0, 0.0])
        history = pd.DataFrame({1995: [1.0, 2.0]})
        with patch.object(historical_weather, "_hydro24", return_value=history):
            result = historical_weather.hydro("NL00", "HRI", data, labels, original)
        np.testing.assert_array_equal(result, original)
        self.assertEqual(historical_weather._REPORT[-1]["source"], "kept 2026")

    def test_electricity_demand_uses_historical_deviation(self):
        data = pd.DataFrame({1: np.full(8760, 100.0), 2: np.full(8760, 200.0)})
        labels = pd.Series({1: "WS061", 2: "WS062"})
        history = pd.DataFrame({1995: np.full(8760, 20.0), 1996: np.full(8760, 10.0)})
        with patch.object(historical_weather, "_nt_electricity", return_value=history):
            result = historical_weather.demand(Path("ELECTRICITY_MARKET 2040.xlsx"), "NL00",
                                               data, labels, pd.Series(np.full(8760, 100.0)))
        np.testing.assert_allclose(result, 200.0)
        self.assertIn("2-year mean", historical_weather._REPORT[-1]["source"])

    def test_demand_and_heat_report_missing_projected_calibration(self):
        data = pd.DataFrame({1: [10.0, np.nan]})
        labels = pd.Series({1: "WS061"})
        original = pd.Series([10.0, 0.0])
        demand = historical_weather.demand(
            Path("ELECTRICITY_MARKET 2040.xlsx"), "NL00", data, labels, original)
        heat = historical_weather.heat("NL00", "HCH4", Path("heat.xlsx"), "NL00", original,
                                       lambda path, sheet: (data, labels, None))
        np.testing.assert_array_equal(demand, original)
        np.testing.assert_array_equal(heat, original)
        self.assertEqual([row["source"] for row in historical_weather._REPORT],
                         ["kept 2026", "kept 2026"])

    def test_heat_profile_uses_fitted_daily_factors(self):
        data = pd.DataFrame({1: np.full(8760, 10.0), 2: np.full(8760, 20.0)})
        labels = pd.Series({1: "WS061", 2: "WS062"})
        fit = {"ratio": np.full(365, 1.5), "capped": 0, "source": "test", "n_years": 2,
               "h_annual_mean": 1.0, "b_jan": 0.0, "b_jul": 0.0}
        with patch.object(historical_weather, "_heat_fit", return_value=fit):
            result = historical_weather.heat("NL00", "HCH4", Path("heat.xlsx"), "NL00",
                                             pd.Series(np.full(8760, 10.0)),
                                             lambda path, sheet: (data, labels, None))
        np.testing.assert_allclose(result, 22.5)

    def test_historical_demand_hook_is_only_called_when_enabled(self):
        raw = pd.DataFrame([["Date", "WS061"], ["hour1", 10.0], ["hour2", 20.0]])
        with (patch.object(demand_pipeline.pd, "read_excel", return_value=raw),
              patch.object(demand_pipeline.common, "select_weather_column", return_value=1),
              patch.object(historical_weather, "demand", return_value=pd.Series([30.0, 40.0])) as transform):
            _, enabled = demand_pipeline._node_series(Path("ELECTRICITY_MARKET 2040.xlsx"), "NL00")
            np.testing.assert_array_equal(enabled, [30.0, 40.0])
            transform.assert_called_once()
            with patch.object(config, "HISTORICAL_WEATHER_YEAR", None):
                _, disabled = demand_pipeline._node_series(Path("ELECTRICITY_MARKET 2040.xlsx"), "NL00")
            np.testing.assert_array_equal(disabled, [10.0, 20.0])
            transform.assert_called_once()

    def test_historical_vre_hook_is_only_called_when_enabled(self):
        raw = pd.DataFrame([["Date", "WS061"], ["hour1", 0.2], ["hour2", 1.2]])
        with (patch.object(Path, "exists", return_value=True),
              patch.object(vre_pipeline.pd, "read_csv", return_value=raw),
              patch.object(vre_pipeline.common, "select_weather_column", return_value=1),
              patch.object(historical_weather, "vre", return_value=pd.Series([0.4, 0.5])) as transform):
            enabled = vre_pipeline._read_cf(Path("profile.csv"))
            np.testing.assert_array_equal(enabled, [0.4, 0.5])
            transform.assert_called_once()
            with patch.object(config, "HISTORICAL_WEATHER_YEAR", None):
                disabled = vre_pipeline._read_cf(Path("profile.csv"))
            np.testing.assert_array_equal(disabled, [0.2, 1.0])
            transform.assert_called_once()

    def test_historical_hydro_hook_is_only_called_when_enabled(self):
        raw = pd.DataFrame([["DAY", "WS061"], [1, 24.0]])
        with (patch.object(Path, "exists", return_value=True),
              patch.object(hydro_pipeline.pd, "read_csv", return_value=raw),
              patch.object(hydro_pipeline.common, "select_weather_column", return_value=1),
              patch.object(historical_weather, "hydro", return_value=np.array([48.0])) as transform):
            enabled = hydro_pipeline._read_inflow_hourly("NL00", "HRI", 2040)
            self.assertEqual(len(enabled), 8760)
            self.assertEqual(enabled.iloc[0], 2.0)
            transform.assert_called_once()
            with patch.object(config, "HISTORICAL_WEATHER_YEAR", None):
                disabled = hydro_pipeline._read_inflow_hourly("NL00", "HRI", 2040)
            self.assertEqual(disabled.iloc[0], 1.0)
            transform.assert_called_once()

    def test_heat_builder_calls_historical_hook_when_enabled(self):
        topology_paths = {name: Path(name) for name in ("ch4_hp", "ch4_b", "h2_hp", "h2_b", "cop")}

        def topology(path, year):
            return {"NL00": {"max_cap_gjh": 360.0}} if path == topology_paths["ch4_hp"] else {}

        with (patch.object(config, "ONSHORE_NODES", ["NL00"]),
              patch.object(heat_pipeline.common, "in_scope", return_value=True),
              patch.object(heat_pipeline, "_heat_topology_paths", return_value=topology_paths),
              patch.object(heat_pipeline, "_thermal_paths", return_value=(Path("h2"), Path("methane"))),
              patch.object(heat_pipeline, "_resolve_canonical_weather", return_value={"ws_label": "WS061"}),
              patch.object(heat_pipeline, "_read_topology", side_effect=topology),
              patch.object(heat_pipeline, "_methane_srmc_eur_per_mwh", return_value=(0.0, {})),
              patch.object(heat_pipeline, "_series_for_label", return_value=pd.Series(np.ones(8760))),
              patch.object(historical_weather, "heat", side_effect=StopAfterHeat) as transform):
            with self.assertRaises(StopAfterHeat):
                heat_pipeline.build(2040, ["NL00"], ["NLh2"])
            transform.assert_called_once()
            with (patch.object(config, "HISTORICAL_WEATHER_YEAR", None),
                  patch.object(heat_pipeline, "_cop_mean_for_label", side_effect=StopAfterHeat)):
                with self.assertRaises(StopAfterHeat):
                    heat_pipeline.build(2040, ["NL00"], ["NLh2"])
            transform.assert_called_once()

    def test_export_writes_historical_report_and_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "snapshot"
            historical_weather._REPORT.append({"family": "wind", "item": "NL00",
                                                "source": "kept 2026", "note": "test fallback"})
            with (patch.object(config, "OUTPUT_DIR", output),
                  patch.object(config, "HISTORICAL_DEMAND_ROOT", Path("demand"), create=True),
                  patch.object(config, "HISTORICAL_PECD_ROOT", Path("pecd"), create=True),
                  patch.object(config, "HISTORICAL_HYDRO_ROOT", Path("hydro"), create=True),
                  patch.object(config, "NINJA_PV_NL", Path("ninja.csv"), create=True),
                  patch.object(config, "note_approximation"),
                  patch.object(historical_weather, "_HEAT_FIT", []),
                  patch.object(orchestrator.schema, "load_templates", return_value={})):
                orchestrator.export({"asset": pd.DataFrame([{"asset": "example"}])})
            provenance = (output / "provenance.txt").read_text()
            self.assertIn("historical_weather: 1995", provenance)
            self.assertIn("historical_demand_root: demand", provenance)
            report = pd.read_csv(output / "historical_weather_report.csv")
            self.assertEqual(report.iloc[0]["source"], "kept 2026")
            self.assertEqual(report.iloc[0]["note"], "test fallback")

    def test_empty_historical_report_has_csv_headers(self):
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(historical_weather, "_HEAT_FIT", []),
              patch.object(config, "note_approximation")):
            historical_weather.write_report(Path(directory))
            report = pd.read_csv(Path(directory) / "historical_weather_report.csv")
            self.assertEqual(list(report.columns), ["family", "item", "source", "note"])
            self.assertTrue(report.empty)

    def test_historical_assembly_resets_cached_sources_and_reports(self):
        workbook = unittest.mock.Mock()
        historical_weather._CACHE[("wb", "example.xlsx")] = workbook
        historical_weather._REPORT.append({"family": "old run"})
        with (patch.object(historical_weather, "_HEAT_FIT", [{"zone": "old run"}]),
              patch.object(orchestrator.schema, "load_templates", side_effect=StopAfterHeat)):
            with self.assertRaises(StopAfterHeat):
                orchestrator.assemble()
            self.assertEqual(historical_weather._CACHE, {})
            self.assertEqual(historical_weather._REPORT, [])
            self.assertEqual(historical_weather._HEAT_FIT, [])
            workbook.close.assert_called_once()

    def test_real_historical_loaders_with_small_synthetic_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            demand_root = root / "demand"
            demand_path = demand_root / "NT" / "Electricity demand profiles" / "2040_National Trends.xlsx"
            demand_path.parent.mkdir(parents=True)
            workbook = openpyxl.Workbook(write_only=True)
            sheet = workbook.create_sheet("IE00")
            sheet.append(["Date", 1995, 1996])
            for hour in range(8760):
                sheet.append([hour + 1, 20.0, 10.0])
            workbook.save(demand_path)

            pecd_root = root / "pecd"
            (pecd_root / "2040").mkdir(parents=True)
            wind_path = pecd_root / "2040" / "PECD_Wind_Onshore_2040_IE00_edition1.csv"
            wind = pd.DataFrame({0: ["Date"] + list(range(8760)),
                                 1: [1995] + [0.1] * 8760, 2: [1996] + [0.3] * 8760})
            wind.to_csv(wind_path, index=False, header=False)

            hydro_root = root / "hydro"
            (hydro_root / "2040").mkdir(parents=True)
            hydro_path = hydro_root / "2040" / "PEMMDB_IE00_Hydro_Inflows_2040.xlsx"
            workbook = openpyxl.Workbook(write_only=True)
            sheet = workbook.create_sheet("Reservoir - Year Dependent")
            sheet.append(["Variable", "Type", 1995, 1996])
            sheet.append([1, "INFLOW", 1.0, 3.0])
            sheet.append([2, "INFLOW", 3.0, 1.0])
            workbook.save(hydro_path)

            with (patch.object(config, "HISTORICAL_DEMAND_ROOT", demand_root, create=True),
                  patch.object(config, "HISTORICAL_PECD_ROOT", pecd_root, create=True),
                  patch.object(config, "HISTORICAL_HYDRO_ROOT", hydro_root, create=True)):
                try:
                    labels = pd.Series({1: "WS061", 2: "WS062"})
                    projected_demand = pd.DataFrame({1: np.full(8760, 100.0),
                                                     2: np.full(8760, 200.0)})
                    demand = historical_weather.demand(
                        Path("ELECTRICITY_MARKET 2040.xlsx"), "IE00", projected_demand, labels,
                        pd.Series(np.full(8760, 100.0)))
                    np.testing.assert_allclose(demand, 200.0)
                    projected_wind = pd.DataFrame({1: np.full(8760, 0.3),
                                                   2: np.full(8760, 0.5)})
                    wind = historical_weather.vre(
                        Path("IE00_CapacityFactors_Wind_Onshore_2040.csv"), projected_wind, labels,
                        pd.Series(np.full(8760, 0.3)))
                    np.testing.assert_allclose(wind, 0.2, atol=1e-10)
                    projected_hydro = pd.DataFrame({1: [10.0, 20.0], 2: [20.0, 40.0]})
                    hydro = historical_weather.hydro(
                        "IE00", "HRI", projected_hydro, labels, np.array([10.0, 20.0]))
                    np.testing.assert_allclose(hydro, [11.25, 33.75])
                    self.assertEqual(len(historical_weather._REPORT), 3)
                finally:
                    for key, value in historical_weather._CACHE.items():
                        if key[0] == "wb":
                            value.close()
                    historical_weather._CACHE.clear()


class StopAfterHeat(Exception):
    pass


if __name__ == "__main__":
    unittest.main()