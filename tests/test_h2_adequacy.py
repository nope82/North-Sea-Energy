import unittest
from unittest.mock import patch

import pandas as pd

import common
import config
import connectivity_pipeline
import hydrogen_pipeline


class HydrogenAdequacyTests(unittest.TestCase):
    def test_capacity_data_matches_country_horizon_totals(self):
        data = pd.read_csv(config.REPO / "h2_adequacy_capacity.csv")
        totals = data.groupby("year")["capacity_mw"].sum().to_dict()
        self.assertEqual(totals, {2030: 1500, 2035: 6000, 2040: 20000, 2050: 20500})
        self.assertEqual(data.groupby(["year", "node"]).size().max(), 1)

    def test_year_mapping_capacity_and_economics(self):
        economics = {
            "producer_efficiency": 0.7,
            "operational_cost": 12.0,
            "commodity_price": 4.0,
            "emission_factor": 0.05,
            "source_year": 2040,
        }
        with patch.object(common, "in_scope", return_value=True), \
                patch.object(hydrogen_pipeline, "smr_investment_dispatch", return_value=economics) as dispatch:
            for year, technology, ccs_on in (
                (2030, "SMR", False),
                (2035, "SMR", False),
                (2040, "SMR_CCS", True),
                (2050, "SMR_CCS", True),
            ):
                with self.subTest(year=year):
                    units = hydrogen_pipeline.extract_h2_adequacy(year)
                    self.assertTrue((units["technology_assumption"] == technology).all())
                    self.assertTrue((units["tulipa_type"] == "producer").all())
                    self.assertTrue((units["carrier"] == "hydrogen").all())
                    self.assertTrue((units["operational_cost"] == 12.0).all())
                    dispatch.assert_called_with(year, ccs_on)

        units_2040 = pd.read_csv(config.REPO / "h2_adequacy_capacity.csv")
        fi = units_2040[(units_2040["year"] == 2040) & units_2040["node"].str.startswith("FI")]
        self.assertEqual(dict(zip(fi["node"], fi["capacity_mw"])),
                         {"FIh2": 1000, "FIh2N": 500, "FIh2S": 1000})

    def test_zone_one_adequacy_unit_connects_to_its_own_demand(self):
        asset = "LTh2Z1_Steam_methane_reformer_CCS_Adequacy"
        units = pd.DataFrame([dict(asset=asset, node="LTh2Z1", tulipa_type="producer",
                                   carrier="hydrogen")])
        flows = connectivity_pipeline.build_flows(units, 2040, set(), {"LTh2", "LTh2Z1"})
        self.assertEqual(len(flows), 1)
        self.assertEqual(flows[0]["from_asset"], asset)
        self.assertEqual(flows[0]["to_asset"], "LTh2Z1_H_Demand_2040")


if __name__ == "__main__":
    unittest.main()