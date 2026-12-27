using System.Globalization;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace Aegis.Gateway;

public sealed partial class DashboardCache
{
    private static readonly string[] EquipmentDiagnosisFields =
    [
        "schemaVersion", "diagnosisId", "modelVersion", "featureSchemaVersion", "frameRef",
        "state", "faultClass", "faultConfidence", "evidence", "reason", "validUntilUtc"
    ];
    private static readonly string[] EquipmentFrameFields =
        ["deviceId", "runId", "sequence", "deviceStateVersion", "modeId", "observedAtUtc"];
    private static readonly string[] ControlAdvisoryFields =
    [
        "schemaVersion", "mode", "policyVersion", "proposalId", "diagnosisRef", "frameRef",
        "state", "action", "expectedEffect", "evidence", "reason", "validUntilUtc"
    ];

    private static readonly IReadOnlyDictionary<string, string> EquipmentEvidenceUnits = new Dictionary<string, string>(StringComparer.Ordinal)
    {
        ["flowErrorLpm"] = "L/min", ["flowDeltaLpm"] = "L/min", ["pressureDeltaKpa"] = "kPa",
        ["valveCommandDeltaPct"] = "%", ["valveTrackingErrorPct"] = "%", ["setpointDeltaLpm"] = "L/min",
        ["badMeasurementCount"] = "count"
    };

    private static JsonObject? ProjectEquipmentDiagnosis(JsonNode? value, JsonArray observations, JsonNode connection,
        JsonNode? ingestion, DateTimeOffset now)
    {
        if (value is not JsonObject diagnosis || !HasExactFields(diagnosis, EquipmentDiagnosisFields)
            || JsonText(diagnosis["schemaVersion"]) != "equipment-diagnosis-1"
            || JsonText(diagnosis["modelVersion"]) != "equipment-rca-rules-v1"
            || JsonText(diagnosis["featureSchemaVersion"]) != "equipment-rca-features-1"
            || !EquipmentIdentifier(diagnosis["diagnosisId"]) || diagnosis["faultConfidence"] is not null
            || diagnosis["evidence"] is not JsonArray evidence || diagnosis["frameRef"] is not JsonObject frame
            || !HasExactFields(frame, EquipmentFrameFields) || !EquipmentReason(diagnosis["reason"]))
            return null;
        try
        {
            if (!EquipmentTimestamp(frame["observedAtUtc"], out var observed) || !CurrentTimestamp(observed, now)
                || !CurrentEquipmentFrame(frame, observations, connection, ingestion, observed, now))
                return null;

            var state = JsonText(diagnosis["state"]);
            if (state == "READY")
            {
                if (JsonText(frame["modeId"]) != "PRODUCTION"
                    || JsonText(diagnosis["faultClass"]) is not ("VALVE_TRACKING_FAULT" or "SUPPLY_PRESSURE_FAULT" or "SENSOR_FAULT"
                        or "DOWNSTREAM_LOAD_CHANGE" or "NORMAL_SETPOINT_TRANSIENT" or "NORMAL_STEADY" or "UNRESOLVED")
                    || !ValidEquipmentEvidence(evidence) || !EquipmentTimestamp(diagnosis["validUntilUtc"], out var expiry)
                    || expiry <= observed || expiry <= now || expiry - observed > TimeSpan.FromSeconds(3))
                    return null;
            }
            else if (state is not ("WARMING" or "UNAVAILABLE") || diagnosis["faultClass"] is not null
                || diagnosis["reason"] is null || diagnosis["validUntilUtc"] is not null || evidence.Count != 0)
                return null;
            return diagnosis.DeepClone().AsObject();
        }
        catch (InvalidDataException)
        {
            return null;
        }
    }

    private static bool CurrentEquipmentFrame(JsonObject frame, JsonArray observations, JsonNode connection, JsonNode? ingestion,
        DateTimeOffset observed, DateTimeOffset now)
    {
        var device = JsonText(frame["deviceId"]);
        var run = JsonText(frame["runId"]);
        var sequence = JsonText(frame["sequence"]);
        var mode = JsonText(frame["modeId"]);
        if (device is null || device != JsonText(connection["deviceId"])
            || !Guid.TryParseExact(run, "D", out var runId) || runId.ToString("D") != run
            || !long.TryParse(sequence, NumberStyles.None, CultureInfo.InvariantCulture, out var index)
            || index.ToString(CultureInfo.InvariantCulture) != sequence
            || connection["lastSequence"] is not JsonValue last || !last.TryGetValue<long>(out var current) || index != current
            || frame["deviceStateVersion"] is not JsonValue revision || !revision.TryGetValue<int>(out var version) || version < 0
            || mode is not ("PRODUCTION" or "SETUP" or "MAINTENANCE")
            || ingestion?["lastObservedAtUtc"] is not { } lastObserved
            || WireValidation.Timestamp(JsonText(lastObserved) ?? "") != observed || observations.Count == 0)
            return false;

        if (ingestion["lastCommittedRunId"] is { } lastRun && (
            JsonText(lastRun) != run || ingestion["lastCommittedSequence"] is not JsonValue lastCommitted
            || !lastCommitted.TryGetValue<long>(out var committed) || index != committed))
            return false;

        var received = WireValidation.Timestamp(JsonText(connection["lastReceivedAtUtc"]) ?? "");
        if (received < observed || !CurrentTimestamp(received, now)) return false;
        foreach (var observation in observations)
        {
            if (observation is not JsonObject row || JsonText(row["deviceId"]) != device
                || JsonText(row["signalKey"]) is not { } signal || JsonText(row["observationId"]) != $"{run}:{sequence}:{signal}"
                || JsonText(row["modeId"]) != mode || row["deviceStateVersion"] is not JsonValue rowRevision
                || !rowRevision.TryGetValue<int>(out var rowVersion) || version != rowVersion
                || WireValidation.Timestamp(JsonText(row["observedAtUtc"]) ?? "") != observed
                || WireValidation.Timestamp(JsonText(row["receivedAtUtc"]) ?? "") != received)
                return false;
        }
        return true;
    }

    private static JsonObject? ProjectControlAdvisory(JsonNode? value, JsonObject diagnosis)
    {
        if (JsonText(diagnosis["state"]) != "READY" || value is not JsonObject advisory
            || !HasExactFields(advisory, ControlAdvisoryFields) || JsonText(advisory["schemaVersion"]) != "control-advisory-1"
            || JsonText(advisory["mode"]) != "SHADOW" || JsonText(advisory["policyVersion"]) != "equipment-guardrails-v1"
            || JsonText(advisory["diagnosisRef"]) != JsonText(diagnosis["diagnosisId"])
            || !JsonNode.DeepEquals(advisory["frameRef"], diagnosis["frameRef"])
            || JsonText(advisory["validUntilUtc"]) != JsonText(diagnosis["validUntilUtc"])
            || advisory["expectedEffect"] is not null || advisory["evidence"] is not JsonArray { Count: 0 })
            return null;

        var fault = JsonText(diagnosis["faultClass"]);
        var state = JsonText(advisory["state"]);
        var reason = JsonText(advisory["reason"]);
        if (state == "EVALUATION_ONLY")
        {
            if (reason != "REVIEW_ONLY" || !EquipmentIdentifier(advisory["proposalId"])
                || advisory["action"] is not JsonObject { Count: 2 } action
                || (fault, JsonText(action["kind"]), JsonText(action["procedureId"])) is not (
                    ("VALVE_TRACKING_FAULT", "INSPECT_VALVE", "review-valve-travel")
                    or ("SUPPLY_PRESSURE_FAULT", "INSPECT_SUPPLY", "review-supply-pressure")
                    or ("SENSOR_FAULT", "VERIFY_SENSOR", "verify-instrument-reading")
                    or ("DOWNSTREAM_LOAD_CHANGE", "CHECK_LOAD", "review-downstream-load")))
                return null;
        }
        else if (advisory["proposalId"] is not null || advisory["action"] is not null
            || (fault, state, reason) is not (
                ("NORMAL_STEADY" or "NORMAL_SETPOINT_TRANSIENT", "NO_ACTION", "NORMAL_OPERATION")
                or ("UNRESOLVED", "BLOCKED", "INSUFFICIENT_EVIDENCE")))
            return null;

        return advisory.DeepClone().AsObject();
    }

    private static bool ValidEquipmentEvidence(JsonArray evidence)
    {
        if (evidence.Count is < 1 or > 4) return false;
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var item in evidence)
            if (item is not JsonObject { Count: 3 } row || JsonText(row["featureId"]) is not { } feature
                || !seen.Add(feature) || !EquipmentEvidenceUnits.TryGetValue(feature, out var unit)
                || JsonText(row["unit"]) != unit || !FiniteNumber(row["value"], out _))
                return false;
        return true;
    }

    private static bool EquipmentReason(JsonNode? reason) => reason is null || JsonText(reason) is
        "WARMUP" or "DISCONTINUITY" or "INACTIVE" or "INVALID_FRAME" or "MISSING_INPUT" or "SIGNAL_QUALITY"
        or "UNAPPROVED_SETPOINT" or "INSUFFICIENT_EXCITATION" or "AMBIGUOUS";

    private static bool EquipmentTimestamp(JsonNode? value, out DateTimeOffset timestamp)
    {
        timestamp = default;
        if (JsonText(value) is not { Length: <= 64 } text || !(text.EndsWith('Z') || text.EndsWith("+00:00", StringComparison.Ordinal)
            || text.EndsWith("-00:00", StringComparison.Ordinal))) return false;
        timestamp = WireValidation.Timestamp(text);
        return true;
    }

    private static bool HasExactFields(JsonObject value, string[] fields) =>
        value.Count == fields.Length && fields.All(value.ContainsKey);

    private static bool EquipmentIdentifier(JsonNode? node) =>
        JsonText(node) is { } value && EquipmentIdentityPattern().IsMatch(value);

    [GeneratedRegex(@"\A[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\z", RegexOptions.CultureInvariant)]
    private static partial Regex EquipmentIdentityPattern();
}
