"""Virtual plant invariants. No server or external clock is needed."""

import unittest
from dataclasses import FrozenInstanceError

from aegis_emulator.plant import (
    DOWNSTREAM_LOAD,
    SENSOR_BIAS,
    SENSOR_DRIFT,
    SENSOR_MISSING,
    SUPPLY_LOSS,
    SUPPLY_OSCILLATION,
    VALVE_LAG,
    VALVE_STICTION,
    Fault,
    PlantConfig,
    Scenario,
    SetpointChange,
    VirtualPlant,
)


def run(plant, steps, adjustment_pct=0.0):
    trace = [(plant.current, plant.truth)]
    for _ in range(steps):
        trace.append((plant.step(adjustment_pct=adjustment_pct), plant.truth))
    return trace


class VirtualPlantTests(unittest.TestCase):
    def test_immutable_observations_and_seeded_runs_are_independent_of_reads(self):
        scenario = Scenario(
            setpoints=(SetpointChange(12, 11.0),),
            faults=(Fault(SUPPLY_OSCILLATION, 20, 60, 10.0),),
        )
        first = VirtualPlant(scenario, seed=11)
        repeated = VirtualPlant(scenario, seed=11)
        other_seed = VirtualPlant(scenario, seed=12)
        initial = first.current
        self.assertEqual(len(initial.signals), 8)
        self.assertEqual(initial.signal("setpointFlowLpm").value, 10.0)
        self.assertEqual(initial.signal("motorCurrentAmp").unit, "A")
        self.assertNotEqual(
            initial.signal("actualFlowLpm"), other_seed.current.signal("actualFlowLpm")
        )
        with self.assertRaises(FrozenInstanceError):
            initial.signal("actualFlowLpm").value = 42
        with self.assertRaises(FrozenInstanceError):
            initial.tick = 42
        for tick, (expected, truth) in enumerate(run(repeated, 80, 1.0)):
            self.assertIs(first.current, first.current)
            self.assertEqual(first.current, expected)
            self.assertEqual(first.truth, truth)
            self.assertEqual(first.current.tick, tick)
            self.assertAlmostEqual(first.current.time_seconds, tick * 0.05)
            if tick < 80:
                first.step(adjustment_pct=1.0)
        self.assertEqual(initial.tick, 0)
        self.assertEqual(initial.signal("setpointFlowLpm").value, 10.0)

    def test_future_fault_does_not_change_observable_prefix_or_instantly_move_flow(
        self,
    ):
        baseline = VirtualPlant(seed=2)
        fault = Fault(SUPPLY_LOSS, 8, 24, 60.0)
        manipulated = VirtualPlant(Scenario(faults=(fault,)), seed=2)
        expected, actual = run(baseline, 25), run(manipulated, 25)
        self.assertEqual(actual[:8], expected[:8])
        onset, onset_truth = actual[8]
        self.assertEqual(onset_truth.active_faults, (fault,))
        self.assertAlmostEqual(
            onset.signal("supplyPressureKpa").value,
            expected[8][0].signal("supplyPressureKpa").value - 60.0,
        )
        self.assertEqual(
            onset.signal("actualFlowLpm"), expected[8][0].signal("actualFlowLpm")
        )
        self.assertLess(actual[11][1].actual_flow_lpm, expected[11][1].actual_flow_lpm)
        self.assertEqual(actual[24][1].active_faults, ())

    def test_downstream_load_changes_flow_at_fixed_setpoint_without_rewriting_supply(
        self,
    ):
        config = PlantConfig(sensor_noise_scale=0.0)
        fault = Fault(DOWNSTREAM_LOAD, 5, 20, 0.9)
        trace = run(VirtualPlant(Scenario(faults=(fault,)), config=config), 20)
        frame, truth = trace[5]
        self.assertAlmostEqual(frame.signal("supplyPressureKpa").value, 250.0)
        self.assertEqual(frame.signal("setpointFlowLpm").value, 10.0)
        self.assertAlmostEqual(truth.actual_flow_lpm, 10.0)
        self.assertLess(trace[10][1].actual_flow_lpm, 10.0)
        self.assertGreater(trace[10][1].supply_pressure_kpa, 250.0)

    def test_legitimate_setpoint_change_and_actuator_lag_move_without_stuck_plateau(
        self,
    ):
        change = SetpointChange(5, 12.0)
        cfg = PlantConfig(sensor_noise_scale=0.0)
        clean = run(VirtualPlant(Scenario(setpoints=(change,)), config=cfg), 180)
        lag = run(
            VirtualPlant(
                Scenario((change,), (Fault(VALVE_LAG, 5, 55, 1.4),)), config=cfg
            ),
            30,
        )
        self.assertEqual(clean[5][0].signal("setpointFlowLpm").value, 12.0)
        self.assertAlmostEqual(clean[5][1].actual_flow_lpm, 10.0)
        self.assertGreater(lag[6][1].valve_position_pct, 50.0)
        self.assertLess(lag[6][1].valve_position_pct, clean[6][1].valve_position_pct)
        self.assertFalse(lag[6][1].valve_stuck)
        self.assertAlmostEqual(clean[-1][1].actual_flow_lpm, 12.0, delta=0.2)
        self.assertFalse(any(truth.tripped for _, truth in clean))

    def test_stiction_plateau_breakaway_and_zero_jump(self):
        change = SetpointChange(5, 12.0)
        cfg = PlantConfig(sensor_noise_scale=0.0)
        jump = Fault(VALVE_STICTION, 5, 60, 7.0, slip_jump_pct=2.0)
        deadband = Fault(VALVE_STICTION, 5, 60, 7.0, slip_jump_pct=0.0)
        trace_jump = run(VirtualPlant(Scenario((change,), (jump,)), config=cfg), 15)
        trace_deadband = run(
            VirtualPlant(Scenario((change,), (deadband,)), config=cfg), 15
        )
        self.assertTrue(trace_jump[6][1].valve_stuck)
        self.assertAlmostEqual(trace_jump[6][1].valve_position_pct, 50.0)
        release = next(
            index for index, (_, truth) in enumerate(trace_jump) if truth.slip_events
        )
        self.assertAlmostEqual(trace_jump[release][1].valve_position_pct, 52.0)
        self.assertAlmostEqual(trace_deadband[release][1].valve_position_pct, 50.0)
        self.assertEqual(trace_deadband[release][1].slip_events, 0)

    def test_sensor_bias_drift_and_missing_preserve_independent_truth_at_onset(self):
        cfg = PlantConfig(sensor_noise_scale=0.0)
        faults = (
            Fault(SENSOR_BIAS, 4, 10, -160.0, signal_key="supplyPressureKpa"),
            Fault(SENSOR_DRIFT, 4, 10, -10.0, signal_key="valveFeedbackPct"),
            Fault(SENSOR_MISSING, 8, 10),
        )
        trace = run(VirtualPlant(Scenario(faults=faults), config=cfg), 11)
        self.assertEqual(trace[4][0].signal("supplyPressureKpa").value, 90.0)
        self.assertAlmostEqual(trace[4][1].supply_pressure_kpa, 250.0)
        self.assertEqual(trace[6][0].signal("valveFeedbackPct").value, 49.0)
        self.assertAlmostEqual(trace[6][1].valve_position_pct, 50.0)
        self.assertEqual(trace[8][0].signal("actualFlowLpm").quality, "MISSING")
        self.assertIsNone(trace[8][0].signal("actualFlowLpm").value)
        self.assertIsNotNone(trace[8][1].actual_flow_lpm)
        self.assertEqual(trace[10][0].signal("actualFlowLpm").quality, "GOOD")
        self.assertFalse(any(truth.tripped for _, truth in trace))

    def test_stiction_reanchors_when_command_reverses(self):
        cfg = PlantConfig(sensor_noise_scale=0.0)
        fault = Fault(VALVE_STICTION, 5, 60, 7.0, slip_jump_pct=2.0)
        scenario = Scenario(
            (SetpointChange(5, 12.0), SetpointChange(13, 8.0)), (fault,)
        )
        trace = run(VirtualPlant(scenario, config=cfg), 18)
        _, before = trace[13]
        _, reversal = trace[14]
        self.assertEqual(before.slip_events, 1)
        self.assertLess(reversal.valve_command_pct, before.valve_command_pct)
        self.assertEqual(reversal.valve_position_pct, before.valve_position_pct)
        self.assertTrue(reversal.valve_stuck)
        reverse_release = next(
            truth for _, truth in trace[14:] if truth.slip_events == 2
        )
        self.assertAlmostEqual(
            reverse_release.valve_position_pct, before.valve_position_pct - 2.0
        )

    def test_missing_flow_inhibits_adjustment_but_not_true_low_flow_dwell(self):
        cfg = PlantConfig(
            sensor_noise_scale=0.0,
            min_supply_pressure_kpa=0.0,
            min_flow_ratio=0.9,
            low_flow_dwell_seconds=0.15,
        )
        faults = (Fault(SUPPLY_LOSS, 5, 20, 230.0), Fault(SENSOR_MISSING, 5, 20))
        plant = VirtualPlant(Scenario(faults=faults), config=cfg)
        trace = run(plant, 5)
        for _ in range(10):
            trace.append((plant.step(adjustment_pct=2.0), plant.truth))
            self.assertEqual(plant.truth.applied_adjustment_pct, 0.0)
        first_low = next(
            truth.tick for _, truth in trace if truth.actual_flow_lpm < 9.0
        )
        self.assertEqual(plant.truth.trip_tick, first_low + 3)
        self.assertEqual(plant.truth.trip_reason, "SUSTAINED_LOW_FLOW")

    def test_adjustment_is_bounded_next_tick_and_independent_virtual_trip_latches(self):
        cfg = PlantConfig(sensor_noise_scale=0.0, max_adjustment_pct=1.5)
        fault = Fault(SUPPLY_LOSS, 4, 10, 170.0)
        plant = VirtualPlant(Scenario(faults=(fault,)), config=cfg)
        initial = plant.current
        plant.step(adjustment_pct=500.0)
        self.assertEqual(initial.signal("valveCommandPct").value, 50.0)
        self.assertAlmostEqual(plant.current.signal("valveCommandPct").value, 51.5)
        self.assertAlmostEqual(plant.truth.applied_adjustment_pct, 1.5)
        for _ in range(3):
            plant.step()
        self.assertTrue(plant.truth.tripped)
        self.assertEqual(plant.truth.trip_tick, 4)
        self.assertEqual(plant.truth.trip_reason, "LOW_SUPPLY_PRESSURE")
        self.assertEqual(plant.current.signal("valveCommandPct").value, 0.0)
        for _ in range(20):
            plant.step(adjustment_pct=2.0)
            self.assertEqual(plant.truth.applied_adjustment_pct, 0.0)
            self.assertEqual(plant.truth.trip_tick, 4)
            self.assertEqual(plant.current.signal("valveCommandPct").value, 0.0)
        self.assertGreater(plant.truth.supply_pressure_kpa, cfg.min_supply_pressure_kpa)
        self.assertLess(plant.truth.actual_flow_lpm, 2.0)
        self.assertFalse(
            VirtualPlant(Scenario(faults=(fault,)), config=cfg).truth.tripped
        )

    def test_invalid_input_does_not_advance_runner(self):
        plant = VirtualPlant()
        with self.assertRaises(ValueError):
            plant.step(adjustment_pct=float("nan"))
        self.assertEqual(plant.current.tick, 0)
        with self.assertRaises(ValueError):
            PlantConfig(dt_seconds=0.0)
        with self.assertRaises(ValueError):
            Fault(SENSOR_MISSING, 2, 2)
        with self.assertRaises(ValueError):
            Scenario(setpoints=(SetpointChange(1, 8.0), SetpointChange(1, 11.0)))


if __name__ == "__main__":
    unittest.main()
