"""Reviewed benefit execution, actual event facts and public entry points."""

from copy import deepcopy
from decimal import Decimal
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from baoxian_api.app import create_app
from baoxian_api.benefit_expressions import Evaluation
from baoxian_api.benefits import BenefitInput, _registry, calculate_benefits, validate_registry
from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.illustration_rules import digest


PRODUCT = 4
GROUP = 'college_education'
PATH = f'/api/products/{PRODUCT}/illustration'
SCHEMA_PATH = PATH + '/benefits/schema'
DUE = ['and', ['fact', 'in_force', 'boolean'], ['fact', 'alive', 'boolean'],
       ['eq', ['fact', 'event_date', 'date'], ['date_add_years', ['fact', 'effective_date', 'date'], 18]]]
FACTS = dict(in_force=True, alive=True, event_date='2042-02-28', effective_date='2024-02-29',
             basic_sum_assured='3600', dividend_benefit='12.3456', deduction='3.001')


def formula(identifier, key, *, group=GROUP, dependencies=()):
    evidence = dict(document_id=7, page=2, reference={'section': '第八条'}, quote='给付大学教育金',
                    layout_key='immutable-layout', layout_sha256='a' * 64, source_sha256='b' * 64)
    return dict(id=identifier, product_id=PRODUCT, document_id=7, title='大学教育金', review_status='supported',
                definition=dict(version=1, result_key=key, group_key=group, dependencies=list(dependencies)),
                evidence=[evidence], evidence_pages=[dict(document_id=7, page_number=2, status='read',
                                                           layout_key=evidence['layout_key'],
                                                           reference=evidence['reference'])])


def binding(rule, *branches):
    definition = rule['definition']
    return dict(product_id=PRODUCT, formula_id=rule['id'], document_id=rule['document_id'],
                definition_sha256=digest(definition), evidence_sha256=digest(rule['evidence']),
                result_key=definition['result_key'], group_key=definition['group_key'], branches=list(branches))


def setup():
    guarantee = formula(22, 'college_guaranteed')
    dividend = formula(23, 'college_dividend')
    legacy = dict(formula(12, 'legacy'), definition=dict(version=1, expression='legacy'))
    rows = [legacy, guarantee, dividend]
    registry = validate_registry(dict(version=1, bindings=[
        binding(guarantee, dict(id='anniversary', when=DUE, amount=[
            'mul', ['fact', 'basic_sum_assured', 'decimal'], ['decimal', '0.10']])),
        binding(dividend, dict(id='anniversary', when=DUE, amount=['fact', 'dividend_benefit', 'decimal'])),
    ], settlements=[dict(product_id=PRODUCT, group_key=GROUP, branches=[
        dict(id='net_education_payment', when=DUE, amount=[
            'sub', ['add', ['result', 'college_guaranteed'], ['result', 'college_dividend']],
            ['fact', 'deduction', 'decimal']]),
    ])]))
    return rows, registry


def cash_fixture():
    table_key = '现金价值|男|1年交'
    target = 'verified_exit.cash.year_end'
    cash = dict(formula(24, 'cash'), definition=dict(
        kind='external_cash_value_fit', version=1, result_key='cash', source_sha256='c' * 64,
        tables={table_key: dict(sex='男', payment_years=1, table_type='现金价值', timing='year_end',
                                unit='每1000元年交保险费为单位', domain={'0': [[0, 1]]}, page=2,
                                table_id='table-A')}))
    return table_key, target, cash, dict(
        kind='formula', engine='external_cash_value.lookup', timing='year_end', target=target, result_key='cash',
        table_keys=[table_key], formula_id=24, formula_document_id=7, source_sha256='c' * 64)


class BenefitRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.rows, self.registry = setup()

    def run_group(self, facts, group=GROUP, **kwargs):
        return calculate_benefits(PRODUCT, self.rows, BenefitInput(group_keys=[group], facts=facts),
                                  registry=self.registry, **kwargs)['groups'][0]

    def test_net_with_real_amounts_and_fixed_anniversary(self):
        output = self.run_group(FACTS)
        self.assertEqual([item['source']['formula_id'] for item in output['components']], [22, 23])
        self.assertEqual([item['amount'] for item in output['components']], ['360.00', '12.3456'])
        self.assertEqual(output['settlement']['amount'], '369.3446')
        self.assertEqual(output['settlement']['used_facts'], FACTS)
        self.assertEqual(output['settlement']['branch_id'], 'net_education_payment')
        self.assertEqual(output['components'][0]['source']['evidence'][0]['quote'], '给付大学教育金')

    def test_missing_input_zero_and_not_applicable_are_distinct(self):
        facts = {key: value for key, value in FACTS.items() if key != 'dividend_benefit'}
        self.assertEqual(self.run_group(facts)['settlement']['missing_inputs'], ['dividend_benefit'])
        self.assertEqual(self.run_group(facts)['settlement']['status'], 'missing_input')
        true_zero = self.run_group(dict(facts, dividend_benefit='0'))['components'][1]
        self.assertEqual((true_zero['status'], true_zero['amount']), ('calculated', '0'))
        not_due = self.run_group(dict(alive=False))['settlement']
        self.assertEqual((not_due['status'], not_due['amount']), ('not_applicable', None))
        blocked = self.run_group(dict(FACTS, dividend_benefit='未核实'))['settlement']
        self.assertEqual((blocked['status'], blocked['amount']), ('unverified', None))

    def test_registry_rejects_code_execution_and_cycles(self):
        for amount in (['result', 'college_guaranteed'], ['eval', '__import__'], ['decimal', 'NaN']):
            with self.subTest(amount=amount):
                registry = deepcopy(self.registry)
                registry['bindings'][0]['branches'][0]['amount'] = amount
                with self.assertRaises(ValueError):
                    validate_registry(registry)

    def test_monthly_schedule_preserves_original_anchor_after_short_month(self):
        date_anchor = ['fact', 'anchor', 'date']
        date_event = ['fact', 'event', 'date']
        delta = ['date_diff_months', date_event, date_anchor]
        matches = ['eq', date_event, ['date_add_months', date_anchor, delta]]
        for anchor, event, months, due in [
            ('2025-01-31', '2025-02-28', 1, True),
            ('2025-01-31', '2025-03-31', 2, True),
            ('2025-01-31', '2025-03-28', 2, False),
            ('2025-01-31', '2024-12-31', -1, True),
        ]:
            with self.subTest(event=event):
                evaluator = Evaluation({'anchor': anchor, 'event': event}, None, None)
                self.assertEqual(evaluator.evaluate(delta), months)
                self.assertEqual(evaluator.evaluate(matches), due)

    def test_rejects_review_or_evidence_changes_even_if_amounts_match(self):
        for field, replacement, reason in (
            ('review_status', 'needs_review', 'formula_or_evidence_unverified'),
            ('evidence', [dict(self.rows[1]['evidence'][0], quote='新引文')], 'formula_or_evidence_version_mismatch'),
            ('definition', dict(self.rows[1]['definition'], version=2), 'formula_or_evidence_version_mismatch'),
            ('evidence_pages', [], 'formula_or_evidence_unverified'),
        ):
            with self.subTest(field=field), patch.dict(self.rows[1], {field: replacement}):
                output = self.run_group(FACTS)
                self.assertEqual(output['components'][0]['reason'], reason)
                self.assertEqual(output['settlement']['status'], 'unverified')
        self.rows.pop(1)
        self.assertEqual(self.run_group(FACTS)['components'][0]['reason'], 'formula_not_current')

    def test_first_matching_branch_does_not_skip_unknown_event(self):
        self.registry['bindings'][0]['branches'] = [
            {'id': 'first', 'when': ['fact', 'special_event', 'boolean'], 'amount': 100},
            {'id': 'ordinary', 'amount': 10},
        ]
        missing = self.run_group(FACTS)['components'][0]
        self.assertEqual(missing['missing_inputs'], ['special_event'])
        self.assertEqual(self.run_group(dict(FACTS, special_event=False))['components'][0]['amount'], '10')

    def test_state_only_vs_amountless_dependency_and_inapplicable_component(self):
        self.registry['bindings'][1]['branches'] = [
            {'id': 'change', 'when': ['fact', 'state_changed', 'boolean'], 'state': {'contract_status': 'in_force'}}
        ]
        self.registry['settlements'][0]['branches'][0]['amount'] = [
            'sum_applicable', ['result', 'college_guaranteed'], ['result', 'college_dividend']]
        output = self.run_group(dict(FACTS, state_changed=True))
        self.assertEqual(output['components'][1]['state'], {'contract_status': 'in_force'})
        self.assertEqual(output['settlement']['reason'], 'amountless_dependency:college_dividend')
        output = self.run_group(dict(FACTS, state_changed=False))
        self.assertEqual(output['settlement']['amount'], '360.00')

    def test_only_bound_same_version_year_end_cash_can_be_used(self):
        table_key, target, cash, edge = cash_fixture()
        exit_rule = formula(25, 'exit', group='exit', dependencies=[edge])
        self.rows.extend((cash, exit_rule))
        self.registry['bindings'].append(binding(exit_rule, dict(
            id='verified_exit', amount=['year_end_cash', target, digest(cash['definition']), digest(cash['evidence'])])))

        def evaluate(confirmed, **changes):
            value = dict(table_key=table_key, payment_years=1, age=0, sex='male', annual_premium='2000',
                         policy_year=1, verified_year_end_equivalence=confirmed, **changes)
            data = BenefitInput(group_keys=['exit'], valuations={target: value})
            return calculate_benefits(PRODUCT, self.rows, data, registry=self.registry, lookup=lookup)['groups'][0]

        self.assertEqual(self.run_group({}, 'exit')['settlement']['missing_inputs'], [f'valuations.{target}'])
        lookup = unittest.mock.Mock(return_value=dict(value=625, quality='external_fit',
                                                       absolute_tolerance=2, relative_tolerance=0.005))
        self.assertEqual(evaluate(False)['settlement']['status'], 'unverified')
        lookup.assert_not_called()
        valid = evaluate(True)['settlement']
        self.assertEqual(valid['amount'], '1250')
        self.assertEqual(valid['valuations'][target]['source']['formula_id'], 24)
        cash['definition']['version'] += 1
        self.assertEqual(evaluate(True)['settlement']['reason'], 'year_end_cash_model_version_mismatch')

    def test_business_token_and_simulation_stay_on_separate_paths(self):
        mocked_reader = AsyncMock(return_value=self.rows)
        run = dict(group_keys=[GROUP], facts=FACTS)
        with tempfile.TemporaryDirectory() as directory:
            credentials = ClientCredentials(Path(directory) / 'test.sqlite3')
            token = credentials.issue('A', 'test-user', 'test-client')
            app = create_app(internal_api_token='test', illustration_reader=mocked_reader,
                             client_credentials=credentials)
            with TestClient(app) as client, patch('baoxian_api.benefits._registry', return_value=self.registry):
                rejected = client.post(PATH + '/benefits', json=run)
                self.assertEqual(rejected.status_code, 401)
                mocked_reader.assert_not_called()
                headers = {'Authorization': f'Bearer {token}'}
                valid = client.post(PATH + '/benefits', json=run, headers=headers)
                self.assertEqual(valid.status_code, 200, valid.text)
                self.assertEqual(valid.json()['groups'][0]['settlement']['amount'], '369.3446')
                invalid = client.post(PATH + '/benefits', json=dict(run, facts={'dividend_benefit': 1.25}),
                                      headers=headers)
                self.assertEqual(invalid.status_code, 400)
                legacy_definition = self.rows[0]['definition']
                legacy = {digest(legacy_definition): dict(
                    term_age=24, evidence_sha256=digest([
                        {k: v for k, v in e.items() if k not in ('layout_key', 'document_id')}
                        for e in self.rows[0]['evidence']]),
                    events=[dict(min_age=18, max_age=18, basis='sum_assured', ratio='0.10')])}
                with patch('baoxian_api.illustration_rules._registry', return_value=legacy):
                    simulation = client.post(PATH, json={'age': 0, 'payment_years': 3, 'basic_amount': '3600'},
                                             headers=headers)
                self.assertEqual(simulation.status_code, 200, simulation.text)
                events = [event for row in simulation.json()['rows'] for event in row.get('events', [])]
                self.assertEqual([(event['formula_id'], event['amount']) for event in events], [(12, '360.00')])


class BenefitRequirementsTest(unittest.TestCase):
    def test_discovery_authentication_versions_and_branch_requirements(self):
        rows, registry = setup()
        reader = AsyncMock(return_value=rows)
        lookup = unittest.mock.Mock()
        with tempfile.TemporaryDirectory() as directory:
            credentials = ClientCredentials(Path(directory) / 'test.sqlite3')
            token = credentials.issue('A', 'test-user', 'test-client')
            app = create_app(internal_api_token='test', illustration_reader=reader,
                             illustration_lookup=lookup, client_credentials=credentials)
            headers = {'Authorization': f'Bearer {token}'}
            with TestClient(app) as client, patch('baoxian_api.benefits._registry', return_value=registry):
                self.assertEqual(client.get(SCHEMA_PATH).status_code, 401)
                self.assertEqual(client.get(SCHEMA_PATH, headers=headers, params={'tenant_id': 'B'}).status_code, 403)
                reader.assert_not_called()
                response = client.get(SCHEMA_PATH, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                output = response.json()
                self.assertEqual(output['status'], 'verified')
                self.assertEqual(output['available_group_keys'], [GROUP])
                group = output['groups'][0]
                guarantee = group['components'][0]
                self.assertEqual(guarantee['source']['evidence'][0]['page'], 2)
                branch = guarantee['branches'][0]
                self.assertEqual([(f['key'], f['type'], f['required']) for f in branch['condition_facts']],
                                 [('in_force', 'boolean', True), ('alive', 'boolean', False),
                                  ('event_date', 'date', False), ('effective_date', 'date', False)])
                self.assertEqual(branch['amount_facts'], [
                    {'key': 'basic_sum_assured', 'type': 'decimal', 'required': False},
                ])
                self.assertEqual(group['settlement']['branches'][0]['amount_facts'][0]['key'], 'deduction')
                rows[1]['definition']['version'] += 1
                moved = client.get(SCHEMA_PATH, headers=headers).json()
                self.assertEqual(moved['status'], 'unverified')
                self.assertEqual(moved['available_group_keys'], [])
                component = moved['groups'][0]['components'][0]
                self.assertEqual(component['reason'], 'formula_or_evidence_version_mismatch')
                self.assertEqual(component['branches'], [])
                self.assertNotIn('evidence', component['source'])
                self.assertEqual(moved['groups'][0]['settlement']['branches'], [])
                unbound = client.get(SCHEMA_PATH.replace(f'/{PRODUCT}/', '/99/'), headers=headers).json()
                self.assertEqual((unbound['status'], unbound['groups']), ('not_bound', []))
        lookup.assert_not_called()

    def test_selected_group_follows_settlement_and_transitive_cross_group_references(self):
        rows, registry = setup()
        table_key, target, cash, edge = cash_fixture()
        offset = formula(25, 'offset', group='deductions')
        exit_rule = formula(26, 'exit', group='exit', dependencies=[edge])
        rows.extend((cash, offset, exit_rule))
        registry['bindings'].extend([
            binding(offset, dict(id='offset', when=['fact', 'contract_in_force', 'boolean'],
                                 amount=['result', 'exit'])),
            binding(exit_rule, dict(id='exit', amount=[
                'if', ['fact', 'use_valuation', 'boolean'],
                ['year_end_cash', target, digest(cash['definition']), digest(cash['evidence'])],
                ['fact', 'event_cash', 'decimal'],
            ])),
        ])
        registry['settlements'][0]['branches'][0]['amount'] = [
            'sub', ['sum_applicable', ['result', 'college_guaranteed'], ['result', 'college_dividend']],
            ['result', 'offset'],
        ]
        validate_registry(registry)

        reader = AsyncMock(return_value={'formulas': rows, 'rates': []})
        app = create_app(internal_api_token='test', illustration_reader=reader)
        headers = {'Authorization': 'Bearer test'}
        with TestClient(app) as client, patch('baoxian_api.benefits._registry', return_value=registry):
            response = client.get(SCHEMA_PATH, headers=headers, params={'group_keys': [GROUP, 'unknown']})
            self.assertEqual(response.status_code, 200, response.text)
            output = response.json()
            self.assertEqual([g['group_key'] for g in output['groups']], [GROUP, 'unknown'])
            self.assertEqual(output['groups'][1]['status'], 'not_bound')
            self.assertEqual(set(output['dependencies']), {'offset', 'exit'})
            self.assertEqual(output['dependencies']['offset']['branches'][0]['amount_results'], ['exit'])
            offset_assumptions = output['dependencies']['offset']['branches'][0]['normal_assumptions']
            self.assertEqual(set(offset_assumptions), {'contract_in_force'})
            self.assertEqual(output['groups'][0]['settlement']['branches'][0]['normal_assumptions'], {})
            receipt = client.post(PATH + '/benefits', headers=headers, json={
                'group_keys': [GROUP], 'facts': dict(FACTS, use_valuation=False, event_cash='3.001'),
            }).json()
            self.assertEqual(receipt['groups'][0]['settlement']['amount'], '369.3446')
            self.assertEqual(receipt['groups'][0]['settlement']['used_assumptions'], offset_assumptions)
            self.assertEqual(receipt['dependencies']['offset']['used_assumptions'], offset_assumptions)
            self.assertEqual(receipt['dependencies']['exit']['used_assumptions'], {})
            branch = output['dependencies']['exit']['branches'][0]
            self.assertEqual(branch['amount_facts'], [
                {'key': 'use_valuation', 'type': 'boolean', 'required': True},
                {'key': 'event_cash', 'type': 'decimal', 'required': False},
            ])
            [valuation] = branch['amount_valuations']
            self.assertEqual((valuation['target'], valuation['required'], valuation['status']), (target, False, 'verified'))
            self.assertEqual(valuation['source']['formula_id'], 24)
            self.assertEqual(valuation['source']['evidence'][0]['page'], 2)
            self.assertEqual(valuation['tables'][0]['table_key'], table_key)
            self.assertEqual(valuation['tables'][0]['basis_input'], 'annual_premium')
            self.assertIn('verified_year_end_equivalence', output['valuation_input_schema']['required'])
            self.assertEqual(client.get(SCHEMA_PATH, headers=headers, params={'group_keys': ' '}).status_code, 400)
            cash['definition']['version'] += 1
            drift = client.get(SCHEMA_PATH, headers=headers, params={'group_keys': GROUP}).json()
            [valuation] = drift['dependencies']['exit']['branches'][0]['amount_valuations']
            self.assertEqual(valuation['reason'], 'year_end_cash_model_version_mismatch')
            self.assertEqual(valuation['tables'], [])
            exit_rule['review_status'] = 'needs_review'
            unsupported = client.get(SCHEMA_PATH, headers=headers, params={'group_keys': GROUP}).json()
            self.assertEqual(unsupported['dependencies']['exit']['status'], 'unverified')
            self.assertEqual(unsupported['dependencies']['exit']['branches'], [])


class BenefitMcpTest(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_tool_rejects_invalid_success_response(self):
        import httpx
        try:
            from baoxian_api.insurance_mcp import build_server
        except ModuleNotFoundError as exc:
            if exc.name != 'mcp':
                raise
            self.skipTest('install the optional mcp extra')

        def invalid_response(request):
            self.assertEqual(request.method, 'GET')
            self.assertEqual(request.url.path, SCHEMA_PATH)
            return httpx.Response(200, json={'product_id': PRODUCT, 'groups': 'invalid'})

        async with httpx.AsyncClient(transport=httpx.MockTransport(invalid_response), base_url='http://test') as http:
            result = await build_server(http).call_tool('get_insurance_benefit_requirements', {'product_id': PRODUCT})
        self.assertTrue(result.isError)
        self.assertEqual(result.structuredContent['code'], 'invalid_service_response')

    async def test_tool_matches_authenticated_http(self):
        try:
            from baoxian_api.insurance_mcp import build_server
        except ModuleNotFoundError as exc:
            if exc.name != 'mcp':
                raise
            self.skipTest('install the optional mcp extra')
        import httpx

        rows, registry = setup()
        request = dict(group_keys=[GROUP], facts=FACTS)
        with tempfile.TemporaryDirectory() as directory:
            credentials = ClientCredentials(Path(directory) / 'test.sqlite3')
            token = credentials.issue('A', 'test-user', 'test-client')
            app = create_app(internal_api_token='test', illustration_reader=AsyncMock(return_value=rows),
                             client_credentials=credentials)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://test',
                headers={'Authorization': f'Bearer {token}'},
            ) as http:
                server = build_server(http)
                tools = {tool.name: tool for tool in await server.list_tools()}
                self.assertTrue(tools['calculate_insurance_benefits'].annotations.readOnlyHint)
                with patch('baoxian_api.benefits._registry', return_value=registry):
                    expected = await http.post(PATH + '/benefits', json=request)
                    actual = await server.call_tool('calculate_insurance_benefits', {
                        'product_id': PRODUCT, 'request': request,
                    })
                self.assertEqual(expected.status_code, 200)
                self.assertFalse(actual.isError)
                self.assertEqual(actual.structuredContent, expected.json())


DEATH_GROUP = 'death_settlement'
DEATH_FACTS = dict(death_occurred=True, insured_birth_date='1980-06-01', event_date='2022-07-02',
                   guaranteed_cash_value_at_event='10000', dividend_cash_value_at_event='1000',
                   allocated_bonus_sum_assured='10000', basic_sum_assured='100000',
                   paid_and_due_premiums_at_current_sum_assured='15000', guaranteed_education_already_paid='3000',
                   premium_shortfall_adjustment_applies=False, deductible_debt='800')
DEATH_ASSUMPTIONS = dict(contract_in_force=True, applicant_intent_caused_event=False,
                         other_clause_exclusion_caused_event=False, suicide_caused_event=False)


def death_fixture():
    shipped = _registry()
    rows, plans = [], []
    # Use the published responsibility and settlement expressions with controlled, version-bound source rows.
    for plan in shipped['bindings']:
        if (plan['product_id'], plan['group_key']) == (PRODUCT, DEATH_GROUP):
            row = formula(plan['formula_id'], plan['result_key'], group=DEATH_GROUP)
            rows.append(row)
            plans.append(binding(row, *deepcopy(plan['branches'])))
    settlements = deepcopy([plan for plan in shipped['settlements']
                            if (plan['product_id'], plan['group_key']) == (PRODUCT, DEATH_GROUP)])
    return rows, validate_registry(dict(version=1, bindings=plans, settlements=settlements))


class NormalBenefitMcpTest(unittest.IsolatedAsyncioTestCase):
    async def test_default_and_strict_use_the_same_reviewed_death_binding(self):
        try:
            from baoxian_api.insurance_mcp import build_server
        except ModuleNotFoundError as exc:
            if exc.name != 'mcp':
                raise
            self.skipTest('install the optional mcp extra')
        import httpx

        rows, registry = death_fixture()
        with tempfile.TemporaryDirectory() as directory, patch('baoxian_api.benefits._registry', return_value=registry):
            credentials = ClientCredentials(Path(directory) / 'test.sqlite3')
            token = credentials.issue('A', 'test-user', 'test-client')
            lookup = unittest.mock.Mock()
            app = create_app(internal_api_token='test', illustration_reader=AsyncMock(return_value=rows),
                             client_credentials=credentials, illustration_lookup=lookup)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://test',
                headers={'Authorization': f'Bearer {token}'},
            ) as http:
                server = build_server(http)

                async def calculate(facts, product_id=PRODUCT, **mode):
                    request = dict(group_keys=[DEATH_GROUP], facts=facts, **mode)
                    path = f'/api/products/{product_id}/illustration/benefits'
                    expected = await http.post(path, json=request)
                    actual = await server.call_tool('calculate_insurance_benefits', {
                        'product_id': product_id, 'request': request,
                    })
                    self.assertEqual(expected.status_code, 200, expected.text)
                    self.assertFalse(actual.isError)
                    self.assertEqual(actual.structuredContent, expected.json())
                    return expected.json(), expected.json()['groups'][0]['settlement']

                normal, settlement = await calculate(DEATH_FACTS)
                self.assertEqual((settlement['status'], settlement['branch_id']), ('calculated', 'covered_death'))
                self.assertEqual(Decimal(settlement['amount']), Decimal('12400'))
                explicit_normal, _ = await calculate(DEATH_FACTS, mode='normal')
                self.assertEqual(explicit_normal, normal)
                self.assertEqual(normal['mode'], 'normal')
                schema = await http.get(SCHEMA_PATH, params={'group_keys': DEATH_GROUP})
                discovered = await server.call_tool('get_insurance_benefit_requirements', {
                    'product_id': PRODUCT, 'group_keys': [DEATH_GROUP],
                })
                self.assertFalse(discovered.isError)
                self.assertEqual(discovered.structuredContent, schema.json())
                self.assertEqual(schema.json()['default_mode'], 'normal')
                self.assertEqual(normal['assumption_version'], schema.json()['assumption_version'])
                assumptions = schema.json()['groups'][0]['settlement']['branches'][0]['normal_assumptions']
                self.assertEqual(set(settlement['used_assumptions']), set(DEATH_ASSUMPTIONS))
                for key, value in DEATH_ASSUMPTIONS.items():
                    self.assertEqual(settlement['used_assumptions'][key], assumptions[key])
                    self.assertEqual(assumptions[key]['value'], value)
                    self.assertEqual(assumptions[key]['version'], normal['assumption_version'])
                self.assertEqual(settlement['input_facts'], DEATH_FACTS)

                scenarios = [
                    ('excluded', dict(DEATH_FACTS, applicant_intent_caused_event=True), {}, 'calculated',
                     '10200', 'excluded_death_applicant_intent', set()),
                    ('false', dict(DEATH_FACTS, contract_in_force=False), {}, 'not_applicable', None, None, set()),
                    ('unknown', dict(DEATH_FACTS, applicant_intent_caused_event=None), {}, 'missing_input',
                     None, 'covered_death', {'applicant_intent_caused_event'}),
                    ('amount', {k: v for k, v in DEATH_FACTS.items() if k != 'dividend_cash_value_at_event'},
                     {}, 'missing_input', None, 'covered_death', {'dividend_cash_value_at_event'}),
                    ('time', {k: v for k, v in DEATH_FACTS.items() if k != 'event_date'}, {},
                     'missing_input', None, 'covered_death', {'event_date'}),
                    ('event', {k: v for k, v in DEATH_FACTS.items() if k != 'death_occurred'}, {},
                     'missing_input', None, 'covered_death', {'death_occurred'}),
                    ('strict', DEATH_FACTS, {'mode': 'strict'}, 'missing_input', None, 'covered_death',
                     set(DEATH_ASSUMPTIONS) | {'contract_reinstated', 'no_civil_capacity_at_event'}),
                    ('strict complete', DEATH_FACTS | DEATH_ASSUMPTIONS, {'mode': 'strict'}, 'calculated',
                     '12400', 'covered_death', set()),
                    ('normal debt', {k: v for k, v in DEATH_FACTS.items() if k != 'deductible_debt'}, {},
                     'calculated', '13200', 'covered_death', set()),
                    ('explicit zero', dict(DEATH_FACTS, deductible_debt=0), {}, 'calculated',
                     '13200', 'covered_death', set()),
                ]
                for name, facts, mode, status, amount, branch, missing in scenarios:
                    with self.subTest(name=name):
                        result, receipt = await calculate(facts, **mode)
                        self.assertEqual((receipt['status'], receipt['branch_id']), (status, branch))
                        if amount is None:
                            self.assertIsNone(receipt['amount'])
                        else:
                            self.assertEqual(Decimal(receipt['amount']), Decimal(amount))
                        self.assertEqual(set(receipt['missing_inputs']), missing)
                        if name.startswith('strict'):
                            self.assertIsNone(result['assumption_version'])
                            self.assertEqual(receipt['used_assumptions'], {})
                        elif name == 'unknown':
                            self.assertIsNone(receipt['input_facts']['applicant_intent_caused_event'])
                            self.assertNotIn('applicant_intent_caused_event', receipt['used_assumptions'])
                        elif name == 'excluded':
                            self.assertIs(receipt['input_facts']['applicant_intent_caused_event'], True)
                            self.assertNotIn('applicant_intent_caused_event', receipt['used_assumptions'])
                            self.assertNotIn('suicide_caused_event', receipt['used_assumptions'])
                        elif name == 'explicit zero':
                            self.assertEqual(receipt['input_facts']['deductible_debt'], 0)
                            self.assertNotIn('deductible_debt', receipt['used_assumptions'])
                        elif name == 'normal debt':
                            self.assertEqual(receipt['used_assumptions']['deductible_debt']['value'], 0)

                _, unbound = await calculate(DEATH_FACTS, product_id=99)
                self.assertEqual(unbound['reason'], 'benefit_group_not_bound')
                self.assertEqual(unbound['used_assumptions'], {})
                rows[0]['evidence'][0]['quote'] += ' amended'
                result, drift = await calculate(DEATH_FACTS)
                self.assertEqual(drift['reason'], 'group_formula_version_unverified')
                self.assertEqual(drift['used_assumptions'], {})
                component = result['groups'][0]['components'][0]
                self.assertEqual(component['reason'], 'formula_or_evidence_version_mismatch')
                self.assertEqual(component['used_assumptions'], {})
            lookup.assert_not_called()


if __name__ == '__main__':
    unittest.main()
