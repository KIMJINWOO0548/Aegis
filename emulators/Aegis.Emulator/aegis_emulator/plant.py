"""Fixed-tick virtual process for local simulations and paired tests."""

import math
from dataclasses import dataclass, replace
from hashlib import blake2b

VALVE_STICTION = "VALVE_STICTION"
VALVE_LAG = "VALVE_LAG"
SUPPLY_LOSS = "SUPPLY_LOSS"
SUPPLY_OSCILLATION = "SUPPLY_OSCILLATION"
SENSOR_BIAS = "SENSOR_BIAS"
SENSOR_DRIFT = "SENSOR_DRIFT"
SENSOR_MISSING = "SENSOR_MISSING"
DOWNSTREAM_LOAD = "DOWNSTREAM_LOAD"

_SIGNAL_UNITS = (
    ("setpointFlowLpm", "L/min"),
    ("actualFlowLpm", "L/min"),
    ("supplyPressureKpa", "kPa"),
    ("valveCommandPct", "%"),
    ("valveFeedbackPct", "%"),
    ("motorCurrentAmp", "A"),
    ("temperatureC", "degC"),
    ("cycleCount", "count"),
)
_SENSOR_NOISE = {
    "actualFlowLpm": 0.015,
    "supplyPressureKpa": 0.12,
    "valveFeedbackPct": 0.06,
    "motorCurrentAmp": 0.008,
    "temperatureC": 0.03,
}
_SENSOR_FAULTS = {SENSOR_BIAS, SENSOR_DRIFT, SENSOR_MISSING}
_NOMINAL_HEAD_KPA = 275.0
_BACK_PRESSURE_KPA = 30.0
_PUMP_RESISTANCE = 0.25
_BASE_LOAD_RESISTANCE = 0.8
_OPEN_VALVE_RESISTANCE = 0.35
_NORMAL_VALVE_TAU_SECONDS = 0.25
_FLOW_TAU_SECONDS = 0.45


def _bounded(name: str, value: float, minimum: float, maximum: float) -> None:
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be a number in [{minimum}, {maximum}]")


def _check_tick(name: str, value: int) -> None:
    if type(value) is not int or not 0 <= value <= 1_000_000_000:
        raise ValueError(
            f"{name} must be a nonnegative integer tick within the scenario range"
        )


@dataclass(frozen=True, slots=True)
class SetpointChange:
    tick: int
    flow_lpm: float

    def __post_init__(self) -> None:
        _check_tick("tick", self.tick)
        _bounded("flow_lpm", self.flow_lpm, 2.0, 13.0)


@dataclass(frozen=True, slots=True)
class Fault:
    """A half-open disturbance [start_tick, end_tick).

    Magnitudes are command-band % points for stiction, seconds for valve lag,
    kPa for supply faults, kPa/(L/min)^2 for load, and native sensor units or
    native units per second for bias or drift. Missing has no magnitude.
    """

    kind: str
    start_tick: int
    end_tick: int
    magnitude: float = 0.0
    signal_key: str = "actualFlowLpm"
    period_seconds: float = 2.0
    slip_jump_pct: float = 2.0

    def __post_init__(self) -> None:
        _check_tick("start_tick", self.start_tick)
        _check_tick("end_tick", self.end_tick)
        if self.end_tick <= self.start_tick:
            raise ValueError("end_tick must follow start_tick")
        ranges = {
            VALVE_STICTION: (0.01, 100.0),
            VALVE_LAG: (_NORMAL_VALVE_TAU_SECONDS, 30.0),
            SUPPLY_LOSS: (0.0, 400.0),
            SUPPLY_OSCILLATION: (0.0, 400.0),
            SENSOR_BIAS: (-10_000.0, 10_000.0),
            SENSOR_DRIFT: (-10_000.0, 10_000.0),
            SENSOR_MISSING: (0.0, 0.0),
            DOWNSTREAM_LOAD: (-0.79, 20.0),
        }
        if self.kind not in ranges:
            raise ValueError(f"unknown disturbance kind {self.kind!r}")
        _bounded("magnitude", self.magnitude, *ranges[self.kind])
        if self.kind in _SENSOR_FAULTS and self.signal_key not in _SENSOR_NOISE:
            raise ValueError(f"{self.signal_key!r} is not a measured analog signal")
        _bounded("period_seconds", self.period_seconds, 0.001, 3600.0)
        _bounded("slip_jump_pct", self.slip_jump_pct, 0.0, 100.0)


@dataclass(frozen=True, slots=True)
class Scenario:
    setpoints: tuple[SetpointChange, ...] = ()
    faults: tuple[Fault, ...] = ()

    def __post_init__(self) -> None:
        setpoints = tuple(sorted(self.setpoints, key=lambda change: change.tick))
        if len({change.tick for change in setpoints}) != len(setpoints):
            raise ValueError("only one setpoint change is allowed per tick")
        faults = tuple(sorted(self.faults, key=lambda fault: fault.start_tick))
        last_end: dict[tuple[str, str], int] = {}
        for fault in faults:
            key = fault.kind, fault.signal_key if fault.kind in _SENSOR_FAULTS else ""
            if fault.start_tick < last_end.get(key, 0):
                raise ValueError(
                    f"overlapping disturbances of the same kind at {key!r}"
                )
            last_end[key] = fault.end_tick
        object.__setattr__(self, "setpoints", setpoints)
        object.__setattr__(self, "faults", faults)


@dataclass(frozen=True, slots=True)
class PlantConfig:
    dt_seconds: float = 0.05
    initial_setpoint_lpm: float = 10.0
    sensor_noise_scale: float = 1.0
    max_adjustment_pct: float = 4.0
    max_valve_rate_pct_per_second: float = 50.0
    min_supply_pressure_kpa: float = 130.0
    max_supply_pressure_kpa: float = 320.0
    max_flow_lpm: float = 16.0
    min_flow_ratio: float = 0.58
    low_flow_dwell_seconds: float = 1.5

    def __post_init__(self) -> None:
        _bounded("dt_seconds", self.dt_seconds, 0.001, 1.0)
        _bounded("initial_setpoint_lpm", self.initial_setpoint_lpm, 2.0, 13.0)
        _bounded("sensor_noise_scale", self.sensor_noise_scale, 0.0, 100.0)
        _bounded("max_adjustment_pct", self.max_adjustment_pct, 0.0, 100.0)
        _bounded(
            "max_valve_rate_pct_per_second",
            self.max_valve_rate_pct_per_second,
            0.01,
            1000.0,
        )
        _bounded("min_supply_pressure_kpa", self.min_supply_pressure_kpa, 0.0, 1000.0)
        _bounded("max_supply_pressure_kpa", self.max_supply_pressure_kpa, 0.0, 1000.0)
        if self.max_supply_pressure_kpa <= self.min_supply_pressure_kpa:
            raise ValueError(
                "max_supply_pressure_kpa must exceed min_supply_pressure_kpa"
            )
        _bounded("max_flow_lpm", self.max_flow_lpm, 0.01, 100.0)
        _bounded("min_flow_ratio", self.min_flow_ratio, 0.0, 1.0)
        _bounded("low_flow_dwell_seconds", self.low_flow_dwell_seconds, 0.001, 3600.0)


@dataclass(frozen=True, slots=True)
class Signal:
    signal_key: str
    value: float | int | None
    unit: str
    quality: str


@dataclass(frozen=True, slots=True)
class Frame:
    """Published observation. The truth sidecar is intentionally separate."""

    tick: int
    time_seconds: float
    signals: tuple[Signal, ...]

    def signal(self, key: str) -> Signal:
        for signal in self.signals:
            if signal.signal_key == key:
                return signal
        raise KeyError(key)


@dataclass(frozen=True, slots=True)
class PlantTruth:
    """Test-only truth and applied input for the interval ending at this tick."""

    tick: int
    time_seconds: float
    accepted_setpoint_lpm: float
    actual_flow_lpm: float
    supply_pressure_kpa: float
    valve_position_pct: float
    valve_command_pct: float
    requested_adjustment_pct: float
    applied_adjustment_pct: float
    active_faults: tuple[Fault, ...]
    valve_stuck: bool
    slip_events: int
    trip_tick: int | None
    trip_reason: str | None

    @property
    def tripped(self) -> bool:
        return self.trip_tick is not None


@dataclass(frozen=True, slots=True)
class _Stiction:
    fault: Fault
    anchor: float
    direction: int = 0
    release_command: float = 0.0
    release_position: float = 0.0


@dataclass(frozen=True, slots=True)
class _PlantState:
    flow_lpm: float
    valve_pct: float
    command_pct: float
    baseline_command_pct: float
    integral_pct: float = 0.0
    previous_measured_flow: float | None = None
    stiction: _Stiction | None = None
    slip_events: int = 0
    low_flow_since_tick: int | None = None


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def _slew(previous: float, target: float, max_delta: float) -> float:
    return _clamp(
        target, max(0.0, previous - max_delta), min(100.0, previous + max_delta)
    )


def _lag(previous: float, target: float, dt: float, tau: float) -> float:
    return previous + (target - previous) * -math.expm1(-dt / tau)


def _nominal_command(target_lpm: float) -> float:
    available = (_NOMINAL_HEAD_KPA - _BACK_PRESSURE_KPA) / target_lpm**2
    valve_resistance = available - _PUMP_RESISTANCE - _BASE_LOAD_RESISTANCE
    return min(100.0, 100 * math.sqrt(_OPEN_VALVE_RESISTANCE / valve_resistance))


def _equilibrium_flow(
    head_kpa: float, load_resistance: float, valve_pct: float
) -> float:
    opening = valve_pct / 100.0
    driving_pressure = max(0.0, head_kpa - _BACK_PRESSURE_KPA)
    resistance = (
        _OPEN_VALVE_RESISTANCE + (_PUMP_RESISTANCE + load_resistance) * opening**2
    )
    return opening * math.sqrt(driving_pressure / resistance)


def _valve_step(
    state: _PlantState, command_pct: float, dt: float, tau: float, fault: Fault | None
) -> tuple[float, _Stiction | None, int]:
    if fault is None:
        return _lag(state.valve_pct, command_pct, dt, tau), None, state.slip_events

    change = command_pct - state.command_pct
    direction = int(change > 0.0) - int(change < 0.0)
    stiction = state.stiction
    if (
        stiction is None
        or stiction.fault != fault
        or stiction.direction not in (0, direction)
    ):
        stiction = _Stiction(fault, state.command_pct)
    if stiction.direction:
        target = _clamp(
            stiction.release_position + command_pct - stiction.release_command,
            0.0,
            100.0,
        )
        return _lag(state.valve_pct, target, dt, tau), stiction, state.slip_events

    displacement = command_pct - stiction.anchor
    if abs(displacement) < fault.magnitude:
        return state.valve_pct, stiction, state.slip_events

    slip_direction = 1 if displacement > 0.0 else -1
    position = _clamp(
        state.valve_pct + slip_direction * fault.slip_jump_pct, 0.0, 100.0
    )
    released = replace(
        stiction,
        direction=slip_direction,
        release_command=command_pct,
        release_position=position,
    )
    return position, released, state.slip_events + int(position != state.valve_pct)


def _pid(
    state: _PlantState,
    target_lpm: float,
    observed_lpm: float,
    dt: float,
    max_delta_pct: float,
) -> tuple[float, float]:
    """Fixed feedforward/PID with derivative on measurement and conditional integration."""
    error = target_lpm - observed_lpm
    derivative = (
        0.0
        if state.previous_measured_flow is None
        else (observed_lpm - state.previous_measured_flow) / dt
    )
    command = _nominal_command(target_lpm) + 6.0 * error - 0.15 * derivative
    previous = state.integral_pct
    trial = _clamp(previous + 2.5 * error * dt, -100.0, 100.0)
    requested = command + trial
    limited = _slew(state.command_pct, requested, max_delta_pct)
    integral = previous if (requested - limited) * error > 0 else trial
    return command + integral, integral


class VirtualPlant:
    """Manually clocked simulation. Reading current or truth never advances it.

    An adjustment is an additive valve-command bias for a single interval.
    It affects the transition from the current tick to the next tick. A fault
    active at the current tick affects that interval, and source-pressure and
    sensor faults are already observable on the onset tick. The independently
    latched virtual trip immediately signals a fail-closed command, isolating
    the process for subsequent integration intervals.
    """

    def __init__(
        self,
        scenario: Scenario = Scenario(),
        *,
        config: PlantConfig = PlantConfig(),
        seed: int = 1,
    ):
        if type(seed) is not int or not -(2**63) <= seed < 2**63:
            raise ValueError("seed must be a signed 64-bit integer")
        self._config = config
        self._seed = seed
        self._setpoints = {
            change.tick: change.flow_lpm for change in scenario.setpoints
        }
        self._faults = scenario.faults
        dwell_ticks = config.low_flow_dwell_seconds / config.dt_seconds
        self._low_flow_dwell_ticks = math.ceil(math.nextafter(dwell_ticks, -math.inf))
        initial_command = _nominal_command(config.initial_setpoint_lpm)
        state = _PlantState(
            config.initial_setpoint_lpm,
            initial_command,
            initial_command,
            initial_command,
        )
        self._publish(state, 0, config.initial_setpoint_lpm, 0.0, 0.0, None, None)

    @property
    def current(self) -> Frame:
        return self._current

    @property
    def truth(self) -> PlantTruth:
        return self._truth

    def step(self, *, adjustment_pct: float = 0.0) -> Frame:
        _bounded("adjustment_pct", adjustment_pct, -1e9, 1e9)
        state, truth, cfg = self._state, self._truth, self._config
        dt = cfg.dt_seconds
        limit = cfg.max_valve_rate_pct_per_second * dt
        observed = self._current.signal("actualFlowLpm").value
        if observed is not None and not 0.0 <= observed <= 30.0:
            observed = None
        integral = state.integral_pct
        applied = 0.0

        if truth.tripped:
            command = baseline = 0.0
            valve, stiction, slips = _valve_step(
                state, command, dt, _NORMAL_VALVE_TAU_SECONDS, None
            )
            equilibrium = 0.0
        else:
            requested = state.baseline_command_pct
            if observed is not None:
                requested, integral = _pid(
                    state, truth.accepted_setpoint_lpm, observed, dt, limit
                )
            baseline = _slew(state.command_pct, requested, limit)
            bias = (
                _clamp(adjustment_pct, -cfg.max_adjustment_pct, cfg.max_adjustment_pct)
                if observed is not None
                else 0.0
            )
            command = _slew(state.command_pct, requested + bias, limit)
            applied = command - baseline
            active = {fault.kind: fault for fault in truth.active_faults}
            tau = (
                active[VALVE_LAG].magnitude
                if VALVE_LAG in active
                else _NORMAL_VALVE_TAU_SECONDS
            )
            valve, stiction, slips = _valve_step(
                state, command, dt, tau, active.get(VALVE_STICTION)
            )
            head, load = self._environment(truth.tick, truth.active_faults)
            equilibrium = _equilibrium_flow(head, load, valve)

        result = _PlantState(
            flow_lpm=_lag(state.flow_lpm, equilibrium, dt, _FLOW_TAU_SECONDS),
            valve_pct=valve,
            command_pct=command,
            baseline_command_pct=baseline,
            integral_pct=integral,
            previous_measured_flow=observed if not truth.tripped else None,
            stiction=stiction,
            slip_events=slips,
            low_flow_since_tick=state.low_flow_since_tick,
        )
        self._publish(
            result,
            truth.tick + 1,
            truth.accepted_setpoint_lpm,
            adjustment_pct,
            applied,
            truth.trip_tick,
            truth.trip_reason,
        )
        return self._current

    def _environment(self, tick: int, faults: tuple[Fault, ...]) -> tuple[float, float]:
        head, load = _NOMINAL_HEAD_KPA, _BASE_LOAD_RESISTANCE
        for fault in faults:
            if fault.kind == SUPPLY_LOSS:
                head -= fault.magnitude
            elif fault.kind == SUPPLY_OSCILLATION:
                elapsed = (tick - fault.start_tick) * self._config.dt_seconds
                head += fault.magnitude * math.sin(
                    math.tau * (elapsed % fault.period_seconds) / fault.period_seconds
                )
            elif fault.kind == DOWNSTREAM_LOAD:
                load += fault.magnitude
        return max(0.0, head), load

    def _publish(
        self,
        state: _PlantState,
        tick: int,
        previous_setpoint: float,
        requested_adjustment: float,
        applied_adjustment: float,
        trip_tick: int | None,
        trip_reason: str | None,
    ) -> None:
        target = self._setpoints.get(tick, previous_setpoint)
        dt = self._config.dt_seconds
        faults = tuple(
            fault for fault in self._faults if fault.start_tick <= tick < fault.end_tick
        )
        head, _ = self._environment(tick, faults)
        pressure = max(0.0, head - _PUMP_RESISTANCE * state.flow_lpm**2)
        if trip_tick is None:
            state, trip_reason = self._trip_check(state, tick, target, pressure)
            if trip_reason is not None:
                trip_tick = tick
                state = replace(
                    state, command_pct=0.0, baseline_command_pct=0.0, stiction=None
                )
        stiction_fault = next(
            (fault for fault in faults if fault.kind == VALVE_STICTION), None
        )
        valve_stuck = (
            trip_tick is None
            and stiction_fault is not None
            and (
                state.stiction is None
                or state.stiction.fault != stiction_fault
                or state.stiction.direction == 0
            )
        )
        time_seconds = tick * dt
        truth = PlantTruth(
            tick=tick,
            time_seconds=time_seconds,
            accepted_setpoint_lpm=target,
            actual_flow_lpm=state.flow_lpm,
            supply_pressure_kpa=pressure,
            valve_position_pct=state.valve_pct,
            valve_command_pct=state.command_pct,
            requested_adjustment_pct=requested_adjustment,
            applied_adjustment_pct=applied_adjustment,
            active_faults=faults,
            valve_stuck=valve_stuck,
            slip_events=state.slip_events,
            trip_tick=trip_tick,
            trip_reason=trip_reason,
        )
        values = (
            target,
            state.flow_lpm,
            pressure,
            state.command_pct,
            state.valve_pct,
            1.1 + 0.0004 * pressure * state.flow_lpm,
            26.0 + 0.1 * state.flow_lpm,
            100 + math.floor(time_seconds / 10),
        )
        signals = tuple(
            self._signal(key, unit, value, tick, faults)
            for (key, unit), value in zip(_SIGNAL_UNITS, values, strict=True)
        )
        self._state, self._truth, self._current = (
            state,
            truth,
            Frame(tick, time_seconds, signals),
        )

    def _trip_check(
        self, state: _PlantState, tick: int, target: float, pressure_kpa: float
    ) -> tuple[_PlantState, str | None]:
        cfg = self._config
        if pressure_kpa < cfg.min_supply_pressure_kpa:
            return state, "LOW_SUPPLY_PRESSURE"
        if pressure_kpa > cfg.max_supply_pressure_kpa:
            return state, "HIGH_SUPPLY_PRESSURE"
        if state.flow_lpm > cfg.max_flow_lpm:
            return state, "HIGH_FLOW"
        if state.flow_lpm >= cfg.min_flow_ratio * target:
            return replace(state, low_flow_since_tick=None), None
        start = state.low_flow_since_tick
        if start is None:
            return replace(state, low_flow_since_tick=tick), None
        if tick - start >= self._low_flow_dwell_ticks:
            return state, "SUSTAINED_LOW_FLOW"
        return state, None

    def _signal(
        self, key: str, unit: str, value: float, tick: int, faults: tuple[Fault, ...]
    ) -> Signal:
        amplitude = _SENSOR_NOISE.get(key, 0.0) * self._config.sensor_noise_scale
        if amplitude:
            digest = blake2b(
                f"{self._seed}:{key}:{tick}".encode(), digest_size=8
            ).digest()
            uniform = int.from_bytes(digest, "big") / 2**64
            value += amplitude * (2.0 * uniform - 1.0)
        for fault in faults:
            if fault.kind not in _SENSOR_FAULTS or fault.signal_key != key:
                continue
            if fault.kind == SENSOR_MISSING:
                return Signal(key, None, unit, "MISSING")
            if fault.kind == SENSOR_BIAS:
                value += fault.magnitude
            elif fault.kind == SENSOR_DRIFT:
                value += (
                    fault.magnitude
                    * (tick - fault.start_tick)
                    * self._config.dt_seconds
                )
        return Signal(key, round(value, 6), unit, "GOOD")
