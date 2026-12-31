from contextlib import ExitStack
import unittest
from unittest.mock import patch

import pandas as pd

import orchestrator


class NetworkYearTests(unittest.TestCase):
    def test_snapshots_use_target_year_for_crossborder_network(self):
        cases = ((2030, 2030), (2035, 2030), (2040, 2035), (2050, 2040))
        for year, previous_year in cases:
            for mode in ("dispatch_snapshot", "investment_snapshot"):
                with self.subTest(year=year, mode=mode), ExitStack() as stack:
                    fleet_year = year if mode == "dispatch_snapshot" else previous_year
                    empty_assets = pd.DataFrame(columns=["asset", "capacity_mw", "tulipa_type"])
                    electricity = pd.DataFrame({"hour": [1], f"NT_{year}_NL00": [0]})
                    hydrogen = pd.DataFrame({"hour": [1], f"NT_{year}_NLh2": [0]})
                    demand = {"assets": empty_assets, "peaks": {}}

                    stack.enter_context(patch.object(orchestrator, "YEAR", year))
                    stack.enter_context(patch.object(orchestrator.config, "MODEL_MODE", mode))
                    stack.enter_context(patch.object(orchestrator.config, "ENABLE_INVESTMENT", mode == "investment_snapshot"))
                    stack.enter_context(patch.object(orchestrator.config, "EXISTING_CAPACITY_YEAR", fleet_year))
                    stack.enter_context(patch.object(orchestrator.config, "ENABLE_H2_TRANSIT_NODES", False))
                    stack.enter_context(patch.object(orchestrator.config, "ENABLE_H2_IMPORT_BANDS", False))
                    stack.enter_context(patch.object(orchestrator.config, "ENABLE_H2_IMPORT_BACKSTOP", False))
                    stack.enter_context(patch.object(orchestrator.config, "OFFSHORE_HUB_MODE", "radial"))
                    stack.enter_context(patch.object(orchestrator.config, "virtual_market_nodes", return_value={}))
                    stack.enter_context(patch.object(orchestrator.config, "note_assumption"))
                    stack.enter_context(patch.object(orchestrator.config, "note_approximation"))
                    stack.enter_context(patch.object(orchestrator.schema, "load_templates", return_value={}))
                    stack.enter_context(patch.object(orchestrator.schema, "schema_columns", return_value={}))
                    stack.enter_context(patch.object(orchestrator.capmod, "collect_capacities", return_value=empty_assets))
                    stack.enter_context(patch.object(orchestrator.vre, "profileless_vre", return_value=[]))
                    stack.enter_context(patch.object(orchestrator.h2, "extract_h2_storage", return_value=empty_assets))
                    stack.enter_context(patch.object(orchestrator.h2, "extract_smr", return_value=empty_assets))
                    stack.enter_context(patch.object(orchestrator.h2, "extract_h2_adequacy", return_value=empty_assets))
                    stack.enter_context(patch.object(orchestrator.xb, "build_boundary_imports", return_value=empty_assets))
                    stack.enter_context(patch.object(orchestrator.dmd, "run", return_value=(demand, electricity, hydrogen)))
                    stack.enter_context(patch.object(orchestrator.techno, "build_cost_table", return_value=empty_assets))
                    stack.enter_context(patch.object(orchestrator.hyd, "build_hydro_profiles", return_value=(pd.DataFrame(), pd.DataFrame(), {})))
                    network = stack.enter_context(patch.object(orchestrator.xb, "to_flows", side_effect=StopAfterNetwork))

                    with self.assertRaises(StopAfterNetwork):
                        orchestrator.assemble()
                    network.assert_called_once_with(year, {"NL00"}, {"NLh2"})


class StopAfterNetwork(Exception):
    pass


if __name__ == "__main__":
    unittest.main()