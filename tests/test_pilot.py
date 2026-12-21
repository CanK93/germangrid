import unittest
from scripts.pilot_gemini import reference_checks
from germangrid.models import Extraction, Tariff, Component

class PilotTest(unittest.TestCase):
    def test_reference_values_and_duplicates(self):
        source = dict(low_lp="10", low_ap="6", high_lp="150", high_ap="0.4",
                      page="2", high_ap_page="2")
        tariffs=[]
        for low, values in [(True, (10,6)), (False, (150,0.4))]:
            tariffs.append(Tariff(category="rlm_annual", area="", voltage="MS", conditions="",
                 hours_min_inclusive=None if low else 2500, hours_max_exclusive=2500 if low else None,
                 scenario="applicable", net_gross="net", components=[
                     Component(kind=k, unit=u, value=v, page=2, original_value=str(v), original_label=k)
                     for k,u,v in zip(("capacity_price","energy_price"),("EUR/kW/year","ct/kWh"),values)]))
        result=Extraction(operator_name="Test",year=2027,document_kind="price_sheet",
                          publication_status="final",valid_from=None,valid_until=None,tariffs=tariffs,notes=[])
        self.assertTrue(all(c["pass"] and c["page_match"] for c in reference_checks(result,source)))
        result.tariffs[0].components[0].value=11
        self.assertFalse(reference_checks(result,source)[0]["pass"])
        result.tariffs.append(result.tariffs[1].model_copy(deep=True))
        self.assertFalse(reference_checks(result,source)[2]["pass"])
