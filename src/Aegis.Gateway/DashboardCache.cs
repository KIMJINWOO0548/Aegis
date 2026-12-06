using System.Globalization;
using System.Net.Http.Headers;
using System.Text.Json;
using System.Text.Json.Nodes;
using Aegis.Contracts;
using Microsoft.AspNetCore.SignalR;

namespace Aegis.Gateway;

public sealed record DashboardSnapshot(string SchemaVersion, DateTimeOffset GeneratedAtUtc, string UpstreamState,
    string SourceMode, string? Message, IReadOnlyList<DashboardDevice> Devices, object Inference);
public sealed record DashboardDevice(string DeviceId, string? EquipmentId, string? ModuleId, JsonNode? Connection,
    JsonNode? Ingestion, JsonArray Observations, JsonNode? Diagnostics, JsonArray Warnings,
    Aegis.SignalProcessing.FlowReviewSnapshot? Review, string EngineState, long? NativeSequence,
    NativeFlowEvidence? NativeFlow = null);

public sealed partial class DashboardCache(GatewaySettings settings, IHttpClientFactory clients, ArchiveReview archive,
    IHubContext<DashboardHub> hub, ProductWorkspace? workspace = null) : BackgroundService
{
    private const int MaxWarningsPerDevice = 32;
    private const string ForecastModelVersion = "flow-risk-logistic-v1";
    private const string ForecastSchemaVersion = "flow-forecast-1";
    private static readonly IReadOnlyDictionary<string, double> ForecastInputLimits = new Dictionary<string, double>(StringComparer.Ordinal)
    {
        ["actualFlowLpm"] = 100, ["setpointFlowLpm"] = 100, ["supplyPressureKpa"] = 2000,
        ["valveCommandPct"] = 100, ["valveFeedbackPct"] = 100
    };
    private static readonly IReadOnlyDictionary<string, string> ForecastFeatureUnits = new Dictionary<string, string>(StringComparer.Ordinal)
    {
        ["currentErrorLpm"] = "L/min", ["errorSlopeLpmPerSecond"] = "L/min/s", ["meanAbsoluteErrorLpm"] = "L/min",
        ["pressureDeltaKpa"] = "kPa", ["valveTrackingErrorPct"] = "%"
    };
    private static readonly object Inference = new { state = "NOT_REGISTERED", message = "No validated ONNX model is registered." };
    private DashboardSnapshot _latest = Empty("CONFIGURATION_REQUIRED");
    private readonly SemaphoreSlim _refresh = new(1, 1);
    public DashboardSnapshot Latest
    {
        get
        {
            var snapshot = Volatile.Read(ref _latest);
            return snapshot with { Devices = snapshot.Devices.Select(device => device with
            {
                Connection = device.Connection?.DeepClone(), Ingestion = device.Ingestion?.DeepClone(),
                Observations = device.Observations.DeepClone().AsArray(), Diagnostics = device.Diagnostics?.DeepClone(),
                Warnings = device.Warnings.DeepClone().AsArray(), Review = device.Review is { } review ? review with
                { Events = review.Events.Select(e => e with { RelatedSignalKeys = e.RelatedSignalKeys.ToArray() }).ToArray() } : null
            }).ToArray() };
        }
    }
    private static DashboardSnapshot Empty(string state) => new("dashboard-1", DateTimeOffset.UtcNow, state, "UNKNOWN",
        state == "CONFIGURATION_REQUIRED" ? "Configure the local API and dashboard credentials." : "Local upstream unavailable.", [], Inference);
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(1));
        do
        {
            await RefreshAsync(stoppingToken);
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken);
            deadline.CancelAfter(TimeSpan.FromMilliseconds(500));
            try { await hub.Clients.All.SendAsync("snapshot", Latest, deadline.Token); }
            catch (Exception error) when (error is OperationCanceledException or IOException or InvalidOperationException) { }
        } while (await timer.WaitForNextTickAsync(stoppingToken));
    }
    public async Task RefreshAsync(CancellationToken cancellationToken)
    {
        await _refresh.WaitAsync(cancellationToken);
        try { await RefreshCoreAsync(cancellationToken); }
        finally { _refresh.Release(); }
    }
    public override async Task StopAsync(CancellationToken cancellationToken)
    {
        try { await base.StopAsync(cancellationToken); }
        finally { await archive.StopAsync(cancellationToken); }
    }
    private async Task RefreshCoreAsync(CancellationToken cancellationToken)
    {
        if (settings.Upstream is null || settings.UpstreamToken is null || settings.DashboardToken is null)
        { Volatile.Write(ref _latest, Empty("CONFIGURATION_REQUIRED")); return; }
        try
        {
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            deadline.CancelAfter(TimeSpan.FromSeconds(5));
            var health = await GetAsync("v1/health", deadline.Token);
            var mode = WireValidation.String(health, "mode") switch { "EMULATORS" => "EMULATORS", "FIXTURE" => "FIXTURES", _ => throw new InvalidDataException() };
            var devices = WireValidation.Array(await GetAsync("v1/devices", deadline.Token), 32);
            var ids = devices.Select(node => WireValidation.Identity(WireValidation.String(node!, "deviceId"))).ToHashSet(StringComparer.Ordinal);
            if (ids.Count != devices.Count) throw new InvalidDataException();
            var connections = Index(await GetAsync("v1/connections", deadline.Token), ids);
            var ingestions = Index(await GetAsync("v1/ingestion", deadline.Token), ids);
            var warnings = WireValidation.Array(await GetAsync("v1/warnings", deadline.Token), MaxWarningsPerDevice * ids.Count);
            var typedWarnings = ContractJson.Deserialize<Warning[]>(warnings.ToJsonString());
            var warningCounts = ids.ToDictionary(id => id, _ => 0, StringComparer.Ordinal);
            foreach (var warning in warnings)
            {
                var deviceId = WireValidation.String(warning!, "deviceId");
                if (!warningCounts.TryGetValue(deviceId, out var count) || count >= MaxWarningsPerDevice) throw new InvalidDataException();
                warningCounts[deviceId] = count + 1;
            }
            var result = new List<DashboardDevice>(32);
            archive.Retain(ids);
            foreach (var id in ids)
            {
                var observations = WireValidation.Observations(await GetAsync($"v1/devices/{Uri.EscapeDataString(id)}/observations", deadline.Token), id);
                var diagnostics = await GetAsync($"v1/devices/{Uri.EscapeDataString(id)}/diagnostics", deadline.Token);
                if (WireValidation.String(diagnostics, "deviceId") != id) throw new InvalidDataException();
                var earlyWarning = diagnostics["earlyWarning"];
                var flowForecast = diagnostics["flowForecast"];
                var equipmentDiagnosis = diagnostics["equipmentDiagnosis"];
                var controlAdvisory = diagnostics["controlAdvisory"];
                diagnostics = WireValidation.Project(diagnostics, ["deviceId", "enabled", "modelVersion", "evaluation", "sampleCount", "flowErrorEwmaLpm", "issues"]);
                if (!Enum.GetNames<ObservationEvaluation>().Contains(WireValidation.String(diagnostics, "evaluation")) || diagnostics["sampleCount"]!.GetValue<long>() < 0) throw new InvalidDataException();
                _ = diagnostics["enabled"]!.GetValue<bool>();
                foreach (var issue in WireValidation.Array(diagnostics["issues"]!, 8))
                    if (!WireValidation.Units.ContainsKey(WireValidation.String(issue!, "signalKey"))) throw new InvalidDataException();
                connections.TryGetValue(id, out var connection);
                if (connection is not null)
                {
                    connection = WireValidation.Project(connection, ["deviceId", "state", "lastReceivedAtUtc", "lastSequence", "acceptedBatches", "rejectedBatches", "droppedBatches", "pollLatencyMs", "reasonCode"]);
                    if (!new[] { "CONNECTING", "CONNECTED", "DISCONNECTED", "REJECTED", "STALE" }.Contains(WireValidation.String(connection, "state"))) throw new InvalidDataException();
                    foreach (var key in new[] { "lastSequence", "acceptedBatches", "rejectedBatches", "droppedBatches" }) if (connection[key] is { } number && number.GetValue<long>() < 0) throw new InvalidDataException();
                    if (connection["pollLatencyMs"] is { } latency && latency.GetValue<double>() < 0) throw new InvalidDataException();
                }
                ingestions.TryGetValue(id, out var ingestion);
                var collectionSupplied = ingestion?["collectionStatus"] is not null;
                string? equipment = null, module = null;
                if (ingestion is not null)
                {
                    var collection = WireValidation.CollectionStatus(ingestion["collectionStatus"]);
                    ingestion = WireValidation.Project(ingestion, ["deviceId", "equipmentId", "moduleId", "transport", "archiveEnabled", "signalCount", "acceptedSignalValues", "archiveCommitMs", "latestAvailableSequence", "pendingBatches", "observedLagMs", "lastObservedAtUtc", "lastCommittedRunId", "lastCommittedSequence"]);
                    equipment = WireValidation.NullableIdentity(ingestion, "equipmentId"); module = WireValidation.NullableIdentity(ingestion, "moduleId");
                    if ((equipment is null) != (module is null) || !new[] { "snapshot", "replay" }.Contains(WireValidation.String(ingestion, "transport"))) throw new InvalidDataException();
                    _ = ingestion["archiveEnabled"]!.GetValue<bool>();
                    foreach (var key in new[] { "signalCount", "acceptedSignalValues", "latestAvailableSequence", "pendingBatches", "lastCommittedSequence" })
                        if (ingestion[key] is { } number && number.GetValue<long>() < 0) throw new InvalidDataException();
                    if (ingestion["signalCount"]!.GetValue<int>() > 512) throw new InvalidDataException();
                    foreach (var key in new[] { "archiveCommitMs", "observedLagMs" }) if (ingestion[key] is { } number && number.GetValue<double>() < 0) throw new InvalidDataException();
                    if (ingestion["lastCommittedRunId"] is { } run && !Guid.TryParse(run.GetValue<string>(), out _)) throw new InvalidDataException();
                    if (collection is not null && !JsonNode.DeepEquals(collection["pendingBatches"], ingestion["pendingBatches"]))
                        collection = null;
                    if (collection is not null)
                        ingestion["collectionStatus"] = collection;
                    ingestion["pendingBatches"] = collection?["pendingBatches"]?.DeepClone();
                }
                var now = DateTimeOffset.UtcNow;
                foreach (var observation in observations)
                {
                    var observed = WireValidation.Timestamp(WireValidation.String(observation!, "observedAtUtc"));
                    var received = WireValidation.Timestamp(WireValidation.String(observation!, "receivedAtUtc"));
                    if (!CurrentTimestamp(observed, now) || !CurrentTimestamp(received, now))
                    { if (observation!["quality"]!.GetValue<string>() == "GOOD") observation["quality"] = "STALE"; if (connection?["state"]?.GetValue<string>() == "CONNECTED") connection["state"] = "STALE"; }
                }
                if (earlyWarning is not null || flowForecast is not null || equipmentDiagnosis is not null)
                {
                    var collection = ingestion?["collectionStatus"];
                    var sourceCurrent = mode == "EMULATORS" && connection?["state"]?.GetValue<string>() == "CONNECTED"
                        && connection["lastReceivedAtUtc"] is { } receipt && CurrentTimestamp(WireValidation.Timestamp(receipt.GetValue<string>()), now)
                        && (collection is null || collection["freshness"]?.GetValue<string>() == "CURRENT"
                            && WireValidation.Timestamp(WireValidation.String(collection, "validUntilUtc")) > now);
                    if (earlyWarning is not null)
                    {
                        var flowInputsCurrent = observations.Count(observation =>
                            (observation?["signalKey"]?.GetValue<string>() is "actualFlowLpm" or "setpointFlowLpm")
                            && observation["quality"]?.GetValue<string>() == "GOOD") == 2;
                        if (ProjectEarlyWarning(earlyWarning, sourceCurrent, flowInputsCurrent, now) is { } warning)
                            diagnostics["earlyWarning"] = warning;
                    }
                    if (flowForecast is not null && ProjectFlowForecast(flowForecast,
                        sourceCurrent && (!collectionSupplied || collection is not null), observations, ingestion, now) is { } forecast)
                        diagnostics["flowForecast"] = forecast;
                    if (sourceCurrent && (!collectionSupplied || collection is not null)
                        && ProjectEquipmentDiagnosis(equipmentDiagnosis, observations, connection!, ingestion, now) is { } diagnosis)
                    {
                        diagnostics["equipmentDiagnosis"] = diagnosis;
                        if (ProjectControlAdvisory(controlAdvisory, diagnosis) is { } advisory)
                            diagnostics["controlAdvisory"] = advisory;
                    }
                }
                var native = archive.Read(id, equipment, module, nativeAllowed: mode == "EMULATORS");
                if (native.NativeFlow is { State: "READY" } flow
                    && !string.Equals(flow.SourceRunId, ingestion?["lastCommittedRunId"]?.GetValue<string>(), StringComparison.OrdinalIgnoreCase))
                {
                    native = native with { EngineState = "UNAVAILABLE", NativeSequence = null,
                        NativeFlow = new("RECOVERING", flow.ObservedAtUtc, Reason: "SOURCE_RUN_CHANGED") };
                }
                result.Add(new(id, equipment, module, connection, ingestion, observations, diagnostics,
                    new JsonArray(warnings.Where(warning => WireValidation.String(warning!, "deviceId") == id).Select(warning => warning!.DeepClone()).ToArray()),
                    native.Review, native.EngineState, native.NativeSequence, native.NativeFlow));
            }
            workspace?.CaptureSafely(typedWarnings);
            Volatile.Write(ref _latest, new("dashboard-1", DateTimeOffset.UtcNow, "CONNECTED", mode, null, result, Inference));
            if (workspace?.PendingEvidence(typedWarnings) is { } pendingWarning)
            {
                try
                {
                    var evidence = await GetAsync($"v1/warnings/{Uri.EscapeDataString(pendingWarning.Id)}/timeline", deadline.Token);
                    workspace.RecordEvidence(pendingWarning, ContractJson.Deserialize<WarningTimeline>(evidence.ToJsonString()));
                }
                catch (Exception error) when (error is HttpRequestException or OperationCanceledException or JsonException
                    or InvalidOperationException or IOException or UnauthorizedAccessException or Microsoft.Data.Sqlite.SqliteException)
                {
                    // Missing evidence is represented independently from the live dashboard.
                }
            }
        }
        catch (Exception error) when (error is HttpRequestException or OperationCanceledException or JsonException or InvalidDataException or InvalidOperationException or FormatException or KeyNotFoundException or ArgumentException or OverflowException or NullReferenceException)
        {
            archive.Unavailable();
            var previous = Latest;
            var history = previous.Devices.Select(device =>
            {
                if (device.Connection is { } connection) connection["state"] = "DISCONNECTED";
                if (device.Ingestion is { } ingestion)
                {
                    ingestion["pendingBatches"] = null;
                    if (ingestion["collectionStatus"] is { } status)
                    {
                        status["freshness"] = "UNAVAILABLE";
                        status["validUntilUtc"] = null;
                        status["receivedAgeMs"] = null;
                        status["pendingBatches"] = null;
                    }
                }
                foreach (var observation in device.Observations)
                    if (observation?["quality"]?.GetValue<string>() == "GOOD") observation["quality"] = "STALE";
                if (device.Diagnostics?["earlyWarning"] is { } warning)
                    device.Diagnostics["earlyWarning"] = InactiveEarlyWarning(warning["observedAtUtc"]);
                if (device.Diagnostics?["flowForecast"] is { } forecast)
                    device.Diagnostics["flowForecast"] = InactiveFlowForecast(forecast["observedAtUtc"], forecast["threshold"]);
                if (device.Diagnostics is JsonObject diagnostics)
                {
                    diagnostics.Remove("equipmentDiagnosis");
                    diagnostics.Remove("controlAdvisory");
                }
                var unavailable = archive.Snapshot(device.DeviceId);
                return device with { Review = unavailable ?? device.Review, EngineState = "UNAVAILABLE",
                    NativeFlow = device.NativeFlow is { } native
                        ? new("UNAVAILABLE", native.ObservedAtUtc, Reason: "UPSTREAM_UNAVAILABLE") : null };
            }).ToArray();
            Volatile.Write(ref _latest, previous with { GeneratedAtUtc = DateTimeOffset.UtcNow,
                UpstreamState = "UNAVAILABLE", Message = "Local upstream unavailable; displaying received history.", Devices = history });
        }
    }
    private static bool CurrentTimestamp(DateTimeOffset timestamp, DateTimeOffset now) =>
        now - timestamp <= TimeSpan.FromSeconds(3) && timestamp <= now.AddSeconds(1);

    private static JsonObject InactiveEarlyWarning(JsonNode? stamp) => new()
    {
        ["modelVersion"] = "flow-trend-v1", ["state"] = "UNAVAILABLE", ["observedAtUtc"] = stamp?.DeepClone(),
        ["sampleCount"] = 0, ["score"] = null, ["warning"] = false, ["reason"] = "INACTIVE", ["evidence"] = null
    };

    private static JsonObject InactiveFlowForecast(JsonNode? stamp, JsonNode? threshold) => new()
    {
        ["schemaVersion"] = ForecastSchemaVersion, ["modelVersion"] = ForecastModelVersion, ["mode"] = "SHADOW",
        ["state"] = "UNAVAILABLE", ["observedAtUtc"] = stamp?.DeepClone(), ["riskScore"] = null,
        ["threshold"] = threshold?.DeepClone(), ["evidence"] = new JsonArray(), ["reason"] = "INACTIVE"
    };

    private static JsonObject? ProjectFlowForecast(JsonNode value, bool sourceCurrent, JsonArray observations,
        JsonNode? ingestion, DateTimeOffset now)
    {
        try
        {
            if (value is not JsonObject forecast || forecast.Count != 9
                || JsonText(forecast["schemaVersion"]) != ForecastSchemaVersion || JsonText(forecast["modelVersion"]) != ForecastModelVersion
                || JsonText(forecast["mode"]) != "SHADOW" || JsonText(forecast["state"]) is not ("READY" or "WARMING" or "UNAVAILABLE")
                || !forecast.TryGetPropertyValue("observedAtUtc", out var stamp) || !forecast.TryGetPropertyValue("riskScore", out var score)
                || !forecast.TryGetPropertyValue("threshold", out var threshold) || !forecast.TryGetPropertyValue("reason", out var reason)
                || forecast["evidence"] is not JsonArray evidence || threshold is not null && !ForecastRatio(threshold))
                return null;

            DateTimeOffset? observed = stamp is null ? null : WireValidation.Timestamp(JsonText(stamp) ?? string.Empty);
            var ready = JsonText(forecast["state"]) == "READY";
            if (ready)
            {
                if (observed is null || !ForecastRatio(score) || threshold is null || reason is not null || !ValidForecastEvidence(evidence))
                    return null;
                if (!CurrentForecastFrame(observations, observed.Value, ingestion))
                    return InactiveFlowForecast(stamp, threshold);
            }
            else if (score is not null || evidence.Count != 0 || JsonText(reason) is not
                ("WARMUP" or "INVALID_INPUT" or "INACTIVE" or "CONFIGURATION_INVALID" or "MODEL_UNAVAILABLE"
                    or "MODEL_HASH_MISMATCH" or "MODEL_INVALID" or "SCORING_FAILED"))
                return null;

            return sourceCurrent && (observed is null || CurrentTimestamp(observed.Value, now))
                ? (JsonObject)forecast.DeepClone() : InactiveFlowForecast(stamp, threshold);
        }
        catch (Exception error) when (error is InvalidDataException or ArgumentException)
        {
            return null;
        }
    }

    private static bool ForecastRatio(JsonNode? value) => FiniteNumber(value, out var number) && number is >= 0 and <= 1;

    private static bool ValidForecastEvidence(JsonArray evidence)
    {
        if (evidence.Count is < 1 or > 3) return false;
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var item in evidence)
        {
            if (item is not JsonObject entry || entry.Count != 4 || JsonText(entry["featureId"]) is not { } id
                || !ForecastFeatureUnits.TryGetValue(id, out var unit) || JsonText(entry["unit"]) != unit
                || !seen.Add(id) || !FiniteNumber(entry["value"], out _) || !FiniteNumber(entry["contribution"], out _))
                return false;
        }
        return true;
    }

    private static bool CurrentForecastFrame(JsonArray observations, DateTimeOffset forecastAt, JsonNode? ingestion)
    {
        (Guid Run, long Sequence, int Version, DateTimeOffset ReceivedAt)? frame = null;
        var count = 0;
        foreach (var node in observations)
        {
            if (node is not JsonObject row || JsonText(row["signalKey"]) is not { } key
                || !ForecastInputLimits.TryGetValue(key, out var maximum)) continue;
            var id = JsonText(row["observationId"])?.Split(':');
            if (JsonText(row["modeId"]) != "PRODUCTION" || JsonText(row["quality"]) != "GOOD"
                || !FiniteNumber(row["value"], out var number) || number < 0 || number > maximum
                || WireValidation.Timestamp(WireValidation.String(row, "observedAtUtc")) != forecastAt
                || id is not { Length: 3 } || id[2] != key || !Guid.TryParseExact(id[0], "D", out var run)
                || !long.TryParse(id[1], NumberStyles.None, CultureInfo.InvariantCulture, out var sequence))
                return false;
            var input = (run, sequence, row["deviceStateVersion"]!.GetValue<int>(),
                WireValidation.Timestamp(WireValidation.String(row, "receivedAtUtc")));
            if (frame is { } expected && expected != input) return false;
            frame = input;
            count++;
        }
        if (count != ForecastInputLimits.Count || frame is not { } coherent) return false;
        if (JsonText(ingestion?["lastCommittedRunId"]) is { } committed
            && (!Guid.TryParse(committed, out var committedRun) || committedRun != coherent.Run)) return false;
        return ingestion?["lastCommittedSequence"] is not { } cursor || coherent.Sequence >= cursor.GetValue<long>();
    }

    private static JsonObject? ProjectEarlyWarning(JsonNode value, bool sourceCurrent, bool flowInputsCurrent, DateTimeOffset now)
    {
        try
        {
            if (value is not JsonObject warning || warning.Count != 8 || JsonText(warning["modelVersion"]) != "flow-trend-v1"
                || JsonText(warning["state"]) is not ("READY" or "WARMING" or "UNAVAILABLE")
                || warning["sampleCount"] is not JsonValue sample || !sample.TryGetValue<int>(out var count) || count is < 0 or > 64
                || warning["warning"] is not JsonValue flag || !flag.TryGetValue<bool>(out var raised)
                || !warning.TryGetPropertyValue("observedAtUtc", out var stamp)
                || !warning.TryGetPropertyValue("score", out var score)
                || !warning.TryGetPropertyValue("reason", out var reason)
                || !warning.TryGetPropertyValue("evidence", out var evidence)
                || reason is not null && JsonText(reason) is not ("WARMUP" or "INVALID_INPUT" or "DISCONTINUITY" or "INACTIVE"))
                return null;

            DateTimeOffset? observed = stamp is null ? null : WireValidation.Timestamp(JsonText(stamp) ?? string.Empty);
            var ready = JsonText(warning["state"]) == "READY";
            if (ready ? observed is null || reason is not null || !FiniteNumber(score, out var ratio) || ratio is < 0 or > 1 || !ValidEvidence(evidence)
                : raised || score is not null || evidence is not null)
                return null;

            return sourceCurrent && (!ready || flowInputsCurrent) && (observed is null || CurrentTimestamp(observed.Value, now))
                ? (JsonObject)warning.DeepClone() : InactiveEarlyWarning(stamp);
        }
        catch (Exception error) when (error is InvalidDataException or ArgumentException)
        {
            return null;
        }
    }

    private static string? JsonText(JsonNode? node) =>
        node is JsonValue value && value.TryGetValue<string>(out var text) ? text : null;

    private static bool FiniteNumber(JsonNode? node, out double number)
    {
        number = 0;
        return node is JsonValue value && value.TryGetValue<double>(out number) && double.IsFinite(number);
    }

    private static bool ValidEvidence(JsonNode? node) => node is JsonObject evidence && evidence.Count == 5
        && FiniteNumber(evidence["currentErrorLpm"], out _) && FiniteNumber(evidence["projectedErrorLpm"], out _)
        && FiniteNumber(evidence["slopeLpmPerSecond"], out _)
        && FiniteNumber(evidence["limitLpm"], out var limit) && limit > 0
        && FiniteNumber(evidence["horizonSeconds"], out var horizon) && horizon > 0;

    private static Dictionary<string, JsonNode> Index(JsonNode node, ISet<string> ids)
    {
        var result = new Dictionary<string, JsonNode>(StringComparer.Ordinal);
        foreach (var row in WireValidation.Array(node, 32))
        { var id = WireValidation.Identity(WireValidation.String(row!, "deviceId")); if (!ids.Contains(id) || !result.TryAdd(id, row!)) throw new InvalidDataException(); }
        return result;
    }
    private async Task<JsonNode> GetAsync(string path, CancellationToken cancellationToken)
    {
        using var request = new HttpRequestMessage(HttpMethod.Get, new Uri(settings.Upstream!, path));
        request.Headers.Add("X-Aegis-Token", settings.UpstreamToken);
        request.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("application/json"));
        using var response = await clients.CreateClient("upstream").SendAsync(request, HttpCompletionOption.ResponseHeadersRead, cancellationToken);
        response.EnsureSuccessStatusCode();
        if (response.Content.Headers.ContentLength is > 262144) throw new InvalidDataException();
        await using var stream = await response.Content.ReadAsStreamAsync(cancellationToken);
        using var buffer = new MemoryStream();
        var bytes = new byte[8192];
        int count;
        while ((count = await stream.ReadAsync(bytes, cancellationToken)) > 0)
        { if (buffer.Length + count > 262144) throw new InvalidDataException(); buffer.Write(bytes, 0, count); }
        return JsonNode.Parse(buffer.ToArray(), documentOptions: new() { MaxDepth = 16 }) ?? throw new InvalidDataException();
    }
}
