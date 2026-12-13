"""Business projections for immutable, registered product snapshots."""
import live
from baoxian_api.insurance_service import InsuranceService
from baoxian_api.illustration import RateConditions
from baoxian_api.illustration_tools import calculate_premium, query_years, YearsInput
from baoxian_api.benefits import BenefitInput


class RegisteredRules:
    options=staticmethod(live.options)
    term=staticmethod(live.trial_term)
    trial=staticmethod(live.run_trial)

    def __init__(self):
        self.service=InsuranceService(None)

    def rules(self,pid):
        return self.service.read_insurance_evidence(pid,snapshot=live.snapshot(pid))['formulas']

    def premium(self,pid,data):
        return self.service.calculate(pid,calculate_premium,RateConditions.model_validate(data),
                                      snapshot=live.snapshot(pid))[1]

    def years(self,pid,conditions,years,metrics):
        args=YearsInput.model_validate(dict(conditions,years=years,metrics=metrics))
        return self.service.calculate(pid,query_years,args,snapshot=live.snapshot(pid))[1]

    def benefits(self,pid,action,data):
        snapshot=live.snapshot(pid)
        if not snapshot.get('benefit_registry'):
            return dict(product_id=pid,status='not_bound',groups=[],available_group_keys=[])
        if action=='requirements':
            return self.service.benefit_requirements(pid,snapshot,None).model_dump(mode='json')
        return self.service.calculate_benefits(pid,snapshot,BenefitInput.model_validate({'mode':'strict',**data}))
