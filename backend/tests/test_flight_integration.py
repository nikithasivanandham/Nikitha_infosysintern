"""Offline integration contract tests. Run from backend with unittest discovery."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from app.research_agent.schemas import (
    DataMode, ErrorInfo, FlightLookupStatus, FlightResult,
    FlightOperationalData, FlightFieldSource, SourceRecord,
)
from app.research_agent.tools import flight_integration as integration
from app.research_agent.tools.flight_tool import FlightToolOutput


class FlightIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.tracking_source = SourceRecord(source_id='test-os', provider='opensky', data_type='synthetic', retrieved_at=self.now)
        self.operational_source = SourceRecord(source_id='test-ci', provider='cirium', data_type='synthetic', retrieved_at=self.now)
        self.tracking = FlightResult(requested_identifier='AIC101', status=FlightLookupStatus.found, provider='opensky', source_id='test-os', data_timestamp=self.now, data={'icao24': '8005b1', 'on_ground': False, 'velocity': 140, 'time_position': self.now.timestamp()})
        self.operational = FlightResult(requested_identifier='AI101', status=FlightLookupStatus.found, provider='cirium-synthetic', source_id='test-ci', data_timestamp=self.now, operational_data=FlightOperationalData(flight_number='AI101', callsign='AIC101', icao24='8005b1', status='delayed', arrival_gate='G12', arrival_delay_minutes=30), field_sources={'operational_data.arrival_gate': FlightFieldSource(provider='cirium-synthetic', source_id='test-ci', data_timestamp=self.now)})

    def outage(self, provider, identifier=None):
        return FlightToolOutput(errors=[ErrorInfo(tool=provider, code='TEST_OUTAGE', message='Simulated outage', retryable=True)], flights=[FlightResult(requested_identifier=identifier, status=FlightLookupStatus.error, provider=provider)] if identifier else [])

    def run_case(self, tracking=None, operational=None, identifier='AI101', mode=DataMode.synthetic, tracking_exception=None, operational_exception=None):
        if tracking is None:
            tracking = FlightToolOutput(flights=[self.tracking], sources=[self.tracking_source])
        if operational is None:
            operational = FlightToolOutput(flights=[self.operational], sources=[self.operational_source])
        with patch.object(integration.settings, 'FLIGHT_TRACKING_PROVIDER', 'none'), \
             patch.object(integration.settings, 'FLIGHT_OPERATIONAL_PROVIDER', 'cirium'), \
             patch.object(integration, 'get_flights', return_value=tracking, side_effect=tracking_exception) as os_mock, \
             patch.object(integration, 'get_cirium_flights', return_value=operational, side_effect=operational_exception):
            result = integration.get_integrated_flights('DEL', [identifier], ['aircraft tracking', 'gate assignments', 'flight status'], mode=mode, integration_enabled=True)
            self.assertEqual(len(result.flights), 1)
            return result, os_mock

    def test_01_both_available(self):
        result, mock = self.run_case()
        f = result.flights[0]
        self.assertEqual(f.provider, 'cirium-synthetic')
        self.assertFalse(f.data)
        self.assertEqual(f.operational_data.arrival_gate, 'G12')
        self.assertEqual(set(f.source_ids), {'test-ci'})
        self.assertEqual({s.source_id for s in result.sources}, {'test-ci'})
        self.assertEqual(f.field_sources['operational_data.arrival_gate'].source_id, 'test-ci')
        self.assertFalse(result.errors)
        mock.assert_not_called()

    def test_02_identity_mismatch(self):
        self.tracking.data['icao24'] = 'abcdef'
        result, _ = self.run_case()
        f = result.flights[0]
        self.assertEqual(f.data, {})
        self.assertIsNotNone(f.operational_data)
        self.assertEqual(len(f.conflicts), 0)
        self.assertEqual(set(f.source_ids), {'test-ci'})
        self.assertIn('aircraft_tracking', f.missing_fields)

    def test_03_opensky_outage(self):
        result, _ = self.run_case(tracking=self.outage('opensky', 'AIC101'))
        f = result.flights[0]
        self.assertEqual(f.status, FlightLookupStatus.found)
        self.assertIsNotNone(f.operational_data)
        self.assertFalse(f.data)
        self.assertFalse(result.errors)

    def test_04_cirium_outage_known_callsign(self):
        result, _ = self.run_case(operational=self.outage('cirium', 'AIC101'), identifier='AIC101')
        f = result.flights[0]
        self.assertEqual(f.status, FlightLookupStatus.error)
        self.assertFalse(f.data)
        self.assertEqual(len(result.errors), 1)

    def test_05_both_outages_with_records(self):
        result, _ = self.run_case(tracking=self.outage('opensky', 'AI101'), operational=self.outage('cirium', 'AI101'))
        self.assertEqual(result.flights[0].status, FlightLookupStatus.error)
        self.assertEqual(len(result.errors), 1)

    def test_06_stale_tracking(self):
        self.tracking.data['time_position'] = self.now.timestamp() - 300
        result, _ = self.run_case(mode=DataMode.live)
        f = result.flights[0]
        self.assertFalse(f.data)
        self.assertIsNotNone(f.operational_data)

    def test_07_missing_operational_fields(self):
        result, _ = self.run_case()
        f = result.flights[0]
        self.assertIn('operational_data.departure_gate', f.missing_fields)
        self.assertNotIn('operational_data.arrival_gate', f.missing_fields)

    def test_08_cirium_exception_isolated(self):
        result, _ = self.run_case(identifier='AIC101', operational_exception=RuntimeError('Mock Cirium exception'))
        self.assertFalse(result.flights[0].data)
        self.assertIsNone(result.flights[0].operational_data)
        self.assertTrue(result.errors)

    def test_09_opensky_exception_isolated(self):
        result, _ = self.run_case(tracking_exception=RuntimeError('Mock OpenSky exception'))
        self.assertIsNotNone(result.flights[0].operational_data)
        self.assertFalse(result.flights[0].data)
        self.assertFalse(result.errors)

    def test_10_both_outages_without_records(self):
        result, _ = self.run_case(tracking=self.outage('opensky'), operational=self.outage('cirium'))
        self.assertEqual(result.flights[0].status, FlightLookupStatus.error)
        self.assertEqual(len(result.errors), 1)

    def test_not_found_is_distinct_from_provider_error(self):
        tracking_not_found = FlightToolOutput(flights=[
            FlightResult(
                requested_identifier='AI101',
                status=FlightLookupStatus.not_found,
                provider='opensky',
            ),
        ])
        operational_not_found = FlightToolOutput(flights=[
            FlightResult(
                requested_identifier='AI101',
                status=FlightLookupStatus.not_found,
                provider='cirium',
            ),
        ])

        not_found, _ = self.run_case(
            tracking=tracking_not_found,
            operational=operational_not_found,
        )
        failed, _ = self.run_case(
            tracking=self.outage('opensky'),
            operational=self.outage('cirium'),
        )

        self.assertEqual(not_found.flights[0].status, FlightLookupStatus.not_found)
        self.assertFalse(not_found.errors)
        self.assertEqual(failed.flights[0].status, FlightLookupStatus.error)
        self.assertEqual(len(failed.errors), 1)

    def test_live_aircraft_match_does_not_authorize_cross_provider_fusion(self):
        result, _ = self.run_case(mode=DataMode.live)
        flight = result.flights[0]

        self.assertNotIn('velocity', flight.data)
        self.assertIn('aircraft_tracking', flight.missing_fields)

    def test_unconfigured_provider_is_not_queried(self):
        with patch.object(integration.settings, 'FLIGHT_OPERATIONAL_PROVIDER', 'none'), \
             patch.object(integration.settings, 'FLIGHT_TRACKING_PROVIDER', 'opensky'), \
             patch.object(integration, 'get_cirium_flights') as cirium, \
             patch.object(integration, 'get_flights', return_value=FlightToolOutput()) as opensky:
            integration._get_integrated_flights_uncached(
                'DEL', ['AI106'], ['aircraft tracking'],
                mode=DataMode.live, integration_enabled=True,
            )

        cirium.assert_not_called()
        opensky.assert_not_called()

    def test_no_configured_provider_is_reported_as_unavailable_not_not_found(self):
        with patch.object(integration.settings, 'FLIGHT_OPERATIONAL_PROVIDER', 'none'), \
             patch.object(integration.settings, 'FLIGHT_TRACKING_PROVIDER', 'none'), \
             patch.object(integration, 'get_cirium_flights') as cirium, \
             patch.object(integration, 'get_flights') as opensky:
            result = integration._get_integrated_flights_uncached(
                'DEL', ['AI106'], ['flight status'],
                mode=DataMode.live, integration_enabled=True,
            )

        self.assertEqual(result.flights[0].status, FlightLookupStatus.error)
        self.assertEqual(result.errors[0].code, 'NO_PROVIDER_CONFIGURED')
        cirium.assert_not_called()
        opensky.assert_not_called()

    def test_disabled_integration_does_not_query_cirium(self):
        with patch.object(integration, 'get_cirium_flights') as cirium:
            result = integration._get_integrated_flights_uncached(
                'DEL', ['AI106'], ['flight status'],
                mode=DataMode.live, integration_enabled=False,
            )

        self.assertEqual(result.flights[0].status, FlightLookupStatus.error)
        self.assertEqual(result.errors[0].code, 'FLIGHT_INTEGRATION_DISABLED')
        cirium.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
