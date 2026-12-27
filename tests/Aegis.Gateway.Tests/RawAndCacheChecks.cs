using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Aegis.Gateway;
using Microsoft.AspNetCore.SignalR;
using Microsoft.Data.Sqlite;

static class RawAndCacheChecks
{
    public static async Task Run(Action<bool, string> check, IHubContext<DashboardHub> hub)
    {
        var settings = new GatewaySettings(new("http://127.0.0.1:8780"), new("http://127.0.0.1:8765"), new('x', 32), new('y', 32), null);
        var source = new SnapshotFactory();
        var cache = new DashboardCache(settings, source, new(settings), hub);
        await Task.WhenAll(Enumerable.Range(0, 4).Select(_ => cache.RefreshAsync(CancellationToken.None)));
        var latest = cache.Latest;
        check(latest.UpstreamState == "CONNECTED" && latest.Devices.Count == 1, "actual collector API shape accepted");
        var device = latest.Devices.Single();
        check(device.Ingestion!["signalCount"]!.GetValue<int>() == 512 && device.Observations.Count == 8, "raw512 signals retain bounded8 dashboard observations");
        check(device.Ingestion["collectionStatus"]?["pendingBatches"]?.GetValue<int>() == 0, "collection status preserves a confirmed zero backlog");
        check(device.EngineState == "ARCHIVE_NOT_CONFIGURED" && device.Review is null, "native archive absence honest");
        check(JsonSerializer.Serialize(latest.Inference).Contains("NOT_REGISTERED"), "inference absence honest");
        check(device.Diagnostics?["earlyWarning"] is null, "legacy diagnostics omit early warning");
        source.EarlyWarning = new JsonObject { ["modelVersion"] = "flow-trend-v1", ["state"] = "READY",
            ["observedAtUtc"] = DateTimeOffset.UtcNow.ToString("O"), ["sampleCount"] = 12, ["score"] = .8,
            ["warning"] = true, ["reason"] = null, ["evidence"] = new JsonObject { ["currentErrorLpm"] = 1.2,
                ["projectedErrorLpm"] = 3.4, ["slopeLpmPerSecond"] = .2, ["limitLpm"] = 3d, ["horizonSeconds"] = 12d } };
        await cache.RefreshAsync(CancellationToken.None);
        check(JsonNode.DeepEquals(cache.Latest.Devices[0].Diagnostics?["earlyWarning"], source.EarlyWarning), "current optional flow warning projected");
        source.EarlyWarning["score"] = 2d;
        await cache.RefreshAsync(CancellationToken.None);
        check(cache.Latest.UpstreamState == "CONNECTED" && cache.Latest.Devices[0].Diagnostics?["earlyWarning"] is null,
            "invalid optional flow warning omitted without hiding normal data");
        source.EarlyWarning["score"] = .8;
        await cache.RefreshAsync(CancellationToken.None);
        source.BadUnit = true;
        await cache.RefreshAsync(CancellationToken.None);
        var historicalWarning = cache.Latest.Devices[0].Diagnostics?["earlyWarning"];
        check(cache.Latest.UpstreamState == "UNAVAILABLE" && historicalWarning?["state"]?.GetValue<string>() == "UNAVAILABLE"
            && historicalWarning["score"] is null && historicalWarning["evidence"] is null
            && !historicalWarning["warning"]!.GetValue<bool>(), "upstream interruption masks a previously live flow warning");
        source.BadUnit = false;
        device.Observations.Clear(); device.Ingestion["signalCount"] = 0;
        check(cache.Latest.Devices[0].Observations.Count == 8 && cache.Latest.Devices[0].Ingestion!["signalCount"]!.GetValue<int>() == 512, "published snapshot mutation isolated");
        source.InvalidCollection = true;
        await cache.RefreshAsync(CancellationToken.None);
        check(cache.Latest.UpstreamState == "CONNECTED" && cache.Latest.Devices[0].Ingestion!["collectionStatus"] is null
            && cache.Latest.Devices[0].Ingestion!["pendingBatches"] is null, "invalid optional evidence is omitted without publishing backlog");
        source.InvalidCollection = false;
        source.Stale = true;
        await cache.RefreshAsync(CancellationToken.None);
        check(cache.Latest.Devices[0].Observations.All(row => row!["quality"]!.GetValue<string>() == "STALE")
            && cache.Latest.Devices[0].Connection!["state"]!.GetValue<string>() == "STALE", "three second stale observations and connection");
        var staleWarning = cache.Latest.Devices[0].Diagnostics?["earlyWarning"];
        check(cache.Latest.UpstreamState == "CONNECTED" && staleWarning?["state"]?.GetValue<string>() == "UNAVAILABLE"
            && staleWarning["score"] is null, "stale source hides the live flow warning without hiding normal data");
        source.BadUnit = true;
        await cache.RefreshAsync(CancellationToken.None);
        check(cache.Latest.UpstreamState == "UNAVAILABLE", "wrong signal unit rejected");
        source.BadUnit = false; source.BadDevice = true;
        await cache.RefreshAsync(CancellationToken.None);
        check(cache.Latest.UpstreamState == "UNAVAILABLE", "wrong observation device rejected");
        check(cache.Latest.Devices.Count == 1 && cache.Latest.Devices[0].Observations.Count == 8
            && cache.Latest.Devices[0].Connection!["state"]!.GetValue<string>() != "CONNECTED",
            "upstream interruption retains explicitly stale history");
        await CheckFlowForecast(check, settings, hub);
        await CheckEquipmentProjection(check, settings, hub);
        const string runEvidence = """
            {"records":[],"runEvidence":{"state":"recorded","scope":"SELECTED_RUN_SEQUENCE_ONLY","storeId":"stored",
              "deviceId":"device-1","runId":"run-1","storedRowsInReceivedWindow":0,
              "recordedGaps":[{"firstSequence":"9007199254740993","lastSequence":"9007199254741003","reason":"REPLAY_OVERFLOW"}],
              "ordinalGapState":"not_assessed","ordinalGaps":null,"resendCount":null}}
            """;
        using var validRun=JsonDocument.Parse(runEvidence);
        check(WireValidation.ValidRunEvidence(validRun.RootElement,"stored","device-1","run-1"),"Selected run supports exact large sequence gaps outside the received window");
        check(!WireValidation.ValidRunEvidence(validRun.RootElement,"different","device-1","run-1"),"Selected run cannot cross store identity");
        using var invalidRun=JsonDocument.Parse(runEvidence.Replace("9007199254741003","2"));
        check(!WireValidation.ValidRunEvidence(invalidRun.RootElement,"stored","device-1","run-1"),"Selected run rejects invalid recorded bounds");
        var crossedRun=runEvidence.Replace("\"records\":[]", """
            "records":[{"deviceId":"device-1","identity":{"storeId":"stored","storeKind":"RAW_V1"},"sourceMetadata":{"runId":"other-run"}}]
            """).Replace("\"storedRowsInReceivedWindow\":0","\"storedRowsInReceivedWindow\":1");
        using var crossed=JsonDocument.Parse(crossedRun);
        check(!WireValidation.ValidRunEvidence(crossed.RootElement,"stored","device-1","run-1"),"A result row must belong to the selected run");

        var directory = Path.Combine(Path.GetTempPath(), "aegis-archive-continuity-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        try
        {
            settings = settings with { ArchiveDirectory = directory };
            var path = Path.Combine(directory, ArchiveReview.FileName("device-1"));
            using var database = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = path, Pooling = false }.ToString());
            database.Open();
            using (var schema = database.CreateCommand())
            {
                schema.CommandText = "PRAGMA user_version=1; CREATE TABLE raw_batches(device_id TEXT NOT NULL,run_id TEXT NOT NULL,sequence INTEGER NOT NULL CHECK(sequence>=0),observed_at_utc TEXT NOT NULL,received_at_utc TEXT NOT NULL,equipment_id TEXT,module_id TEXT,payload_json TEXT NOT NULL,PRIMARY KEY(device_id,run_id,sequence));";
                schema.ExecuteNonQuery();
            }
            var start = DateTimeOffset.UtcNow.AddSeconds(-6);
            const string run = "b8e088cc-712a-4b43-ae5a-9fc49b98ab6b";
            using (var transaction = database.BeginTransaction())
            {
                for (var i = 0; i < 600; i++) Insert(database, transaction, run, i, start.AddMilliseconds(i * 10), i is >= 250 and <= 270 ? 14 : 10, i == 0);
                transaction.Commit();
            }
            database.Close();
            var original = File.ReadAllBytes(path);
            var archive = new ArchiveReview(settings);
            var first = archive.Read("device-1", "equipment-1", "module-1");
            check(first.NativeSequence == 255 && first.EngineState == "UNAVAILABLE", "archive read bounded four pages of64");
            var second = archive.Read("device-1", "equipment-1", "module-1");
            check(second.NativeSequence == 511 && second.Review!.Events.Single().SampleCount == 21
                && second.Review.Events[0].EndReason == "RETURNED_TO_CONTEXT", "catchup preserves pulse across page boundary");
            var third = archive.Read("device-1", "equipment-1", "module-1");
            check(third.NativeSequence == 599 && third.EngineState == "RUNNING" && third.Review!.ContextSampleCount > 5, "every committed raw frame consumed");
            var restarted = new ArchiveReview(settings);
            restarted.Read("device-1", "equipment-1", "module-1"); restarted.Read("device-1", "equipment-1", "module-1");
            var replay = restarted.Read("device-1", "equipment-1", "module-1");
            check(replay.NativeSequence == 599 && replay.Review!.EventCount == third.Review!.EventCount, "restart reconstructs committed review");
            check(original.SequenceEqual(File.ReadAllBytes(path)), "committed archive bytes unchanged after replay");
            database.Open();
            Insert(database, null, "61ec4caa-181f-4141-9472-3f9d558b026f", 0, DateTimeOffset.UtcNow, 10, false);
            var newRun = archive.Read("device-1", "equipment-1", "module-1");
            check(newRun.NativeSequence == 0 && newRun.EngineState == "RUNNING" && newRun.Review!.EventCount == 1, "new source run continues archive row cursor");
        }
        finally { Directory.Delete(directory, true); }
    }

    private static JsonObject ReadyForecast(string stamp) =>
        new() { ["schemaVersion"] = "flow-forecast-1", ["modelVersion"] = "flow-risk-logistic-v1",
            ["mode"] = "SHADOW", ["state"] = "READY", ["observedAtUtc"] = stamp, ["riskScore"] = 0d, ["threshold"] = .55d,
            ["evidence"] = new JsonArray(new JsonObject { ["featureId"] = "pressureDeltaKpa", ["value"] = -.5d,
                ["unit"] = "kPa", ["contribution"] = -.75d }), ["reason"] = null };

    private static async Task CheckFlowForecast(Action<bool, string> check, GatewaySettings settings, IHubContext<DashboardHub> hub)
    {
        var observedAt = DateTimeOffset.UtcNow;
        var stamp = observedAt.ToString("O");
        const string sourceRun = "b8e088cc-712a-4b43-ae5a-9fc49b98ab6b";
        var observations = JsonSerializer.SerializeToNode(WireValidation.Units.Select(pair => new
        {
            schemaVersion = Aegis.Contracts.Contract.Version, observationId = $"{sourceRun}:599:{pair.Key}",
            deviceId = "device-1", signalKey = pair.Key, value = 1d, unit = pair.Value,
            observedAtUtc = stamp, receivedAtUtc = stamp, quality = "GOOD", deviceStateVersion = 1, modeId = "PRODUCTION"
        }).ToArray())!.AsArray();
        JsonObject Input(string key) => observations.Single(row => row?["signalKey"]?.GetValue<string>() == key)!.AsObject();
        var source = new SnapshotFactory { ObservationOverride = observations, SnapshotTime = observedAt };
        var cache = new DashboardCache(settings, source, new(settings), hub);
        async Task<JsonNode?> Refresh()
        {
            await cache.RefreshAsync(CancellationToken.None);
            return cache.Latest.Devices[0].Diagnostics?["flowForecast"];
        }
        void Inactive(JsonNode? forecast, string name, string upstreamState = "CONNECTED") => check(cache.Latest.UpstreamState == upstreamState
            && forecast?["state"]?.GetValue<string>() == "UNAVAILABLE"
            && forecast["reason"]?.GetValue<string>() == "INACTIVE" && forecast["riskScore"] is null
            && forecast["evidence"] is JsonArray { Count: 0 }, name);

        check(await Refresh() is null, "legacy diagnostics omit optional shadow forecast");
        var live = ReadyForecast(stamp);
        source.FlowForecast = live;
        check(JsonNode.DeepEquals(await Refresh(), live), "fresh coherent shadow forecast retains zero risk and signed evidence");
        check(JsonSerializer.Serialize(cache.Latest.Inference).Contains("NOT_REGISTERED"), "shadow forecast does not activate generic inference");

        var pressure = Input("supplyPressureKpa");
        pressure["quality"] = "BAD";
        Inactive(await Refresh(), "bad required signal masks READY forecast");
        pressure["quality"] = "GOOD";
        pressure["value"] = 2001d;
        Inactive(await Refresh(), "out-of-contract input masks READY forecast");
        pressure["value"] = 1d;
        observations.Remove(pressure);
        Inactive(await Refresh(), "missing required signal masks READY forecast");
        observations.Add(pressure);
        pressure["modeId"] = "MAINTENANCE";
        Inactive(await Refresh(), "mixed operating modes mask READY forecast");
        pressure["modeId"] = "PRODUCTION";
        pressure["deviceStateVersion"] = 2;
        Inactive(await Refresh(), "mixed device state versions mask READY forecast");
        pressure["deviceStateVersion"] = 1;
        pressure["receivedAtUtc"] = observedAt.AddMilliseconds(-1).ToString("O");
        Inactive(await Refresh(), "mixed receipt timestamps mask READY forecast");
        pressure["receivedAtUtc"] = stamp;
        pressure["observationId"] = $"{sourceRun}:598:supplyPressureKpa";
        Inactive(await Refresh(), "mixed batch sequences mask READY forecast");
        pressure["observationId"] = $"{sourceRun}:599:supplyPressureKpa";
        source.CommittedRun = "1d168303-b32f-4cb3-b840-b7b7d8a7df26";
        Inactive(await Refresh(), "changed committed source run masks READY forecast");
        source.CommittedRun = sourceRun;

        live["observedAtUtc"] = observedAt.AddMilliseconds(-1).ToString("O");
        Inactive(await Refresh(), "forecast must describe the exact observed frame");
        live["observedAtUtc"] = stamp;
        source.Stale = true;
        Inactive(await Refresh(), "stale receipt masks READY forecast");
        source.Stale = false;
        source.InvalidCollection = true;
        Inactive(await Refresh(), "invalid collection evidence masks READY forecast");
        source.InvalidCollection = false;

        live["evidence"]![0]!["unit"] = "L/min";
        check(await Refresh() is null && cache.Latest.UpstreamState == "CONNECTED" && cache.Latest.Devices[0].Observations.Count == 8,
            "malformed optional forecast does not hide legacy diagnostics or observations");
        live["evidence"]![0]!["unit"] = "kPa";
        check(JsonNode.DeepEquals(await Refresh(), live), "coherent forecast returns after isolated advisory failures");

        source.UpstreamOffline = true;
        Inactive(await Refresh(), "upstream outage removes a previously published shadow score", "UNAVAILABLE");
        check(cache.Latest.UpstreamState == "UNAVAILABLE" && cache.Latest.Devices[0].Observations.Count == 8,
            "upstream outage retains observation history");
    }

    private static async Task CheckEquipmentProjection(Action<bool, string> check, GatewaySettings settings, IHubContext<DashboardHub> hub)
    {
        const string run = "b8e088cc-712a-4b43-ae5a-9fc49b98ab6b";
        var now = DateTimeOffset.UtcNow;
        var stamp = now.ToString("O");
        var expiry = now.AddSeconds(3).ToString("O");
        var observations = JsonSerializer.SerializeToNode(WireValidation.Units.Select(pair => new
        {
            schemaVersion = Aegis.Contracts.Contract.Version, observationId = $"{run}:599:{pair.Key}",
            deviceId = "device-1", signalKey = pair.Key, value = pair.Key == "actualFlowLpm" ? (double?)null : 1d, unit = pair.Value,
            observedAtUtc = stamp, receivedAtUtc = stamp, quality = pair.Key == "actualFlowLpm" ? "MISSING" : "GOOD",
            deviceStateVersion = 1, modeId = "PRODUCTION"
        }).ToArray())!.AsArray();
        var frame = new JsonObject
        {
            ["deviceId"] = "device-1", ["runId"] = run, ["sequence"] = "599", ["deviceStateVersion"] = 1,
            ["modeId"] = "PRODUCTION", ["observedAtUtc"] = stamp
        };
        var diagnosis = new JsonObject
        {
            ["schemaVersion"] = "equipment-diagnosis-1", ["diagnosisId"] = "d-599", ["modelVersion"] = "equipment-rca-rules-v1",
            ["featureSchemaVersion"] = "equipment-rca-features-1", ["frameRef"] = frame.DeepClone(), ["state"] = "READY",
            ["faultClass"] = "SENSOR_FAULT", ["faultConfidence"] = null, ["reason"] = "SIGNAL_QUALITY", ["validUntilUtc"] = expiry,
            ["evidence"] = new JsonArray(new JsonObject { ["featureId"] = "badMeasurementCount", ["value"] = 1, ["unit"] = "count" })
        };
        var advisory = new JsonObject
        {
            ["schemaVersion"] = "control-advisory-1", ["mode"] = "SHADOW", ["policyVersion"] = "equipment-guardrails-v1",
            ["proposalId"] = "shadow-d-599", ["diagnosisRef"] = "d-599", ["frameRef"] = frame.DeepClone(), ["state"] = "EVALUATION_ONLY",
            ["action"] = new JsonObject { ["kind"] = "VERIFY_SENSOR", ["procedureId"] = "verify-instrument-reading" },
            ["expectedEffect"] = null, ["evidence"] = new JsonArray(), ["reason"] = "REVIEW_ONLY", ["validUntilUtc"] = expiry
        };
        var source = new SnapshotFactory
        {
            SnapshotTime = now, ObservationOverride = observations, EquipmentDiagnosis = diagnosis, ControlAdvisory = advisory
        };
        var cache = new DashboardCache(settings, source, new(settings), hub);
        async Task<JsonNode?> Refresh()
        {
            await cache.RefreshAsync(CancellationToken.None);
            return cache.Latest.Devices[0].Diagnostics;
        }

        var live = await Refresh();
        check(JsonNode.DeepEquals(live?["equipmentDiagnosis"], diagnosis) && JsonNode.DeepEquals(live?["controlAdvisory"], advisory),
            "coherent v3 equipment results and named inspection survive a missing measurement");
        advisory["action"]!["delta"] = 1;
        var unsafeAdvice = await Refresh();
        check(cache.Latest.UpstreamState == "CONNECTED" && JsonNode.DeepEquals(unsafeAdvice?["equipmentDiagnosis"], diagnosis)
            && unsafeAdvice?["controlAdvisory"] is null, "numerical advisory contaminant does not discard diagnosis or disconnect gateway");
        advisory["action"]!.AsObject().Remove("delta");
        diagnosis["frameRef"]!["sequence"] = "598";
        var mixed = await Refresh();
        check(cache.Latest.UpstreamState == "CONNECTED" && mixed?["equipmentDiagnosis"] is null && mixed?["controlAdvisory"] is null,
            "split upstream reads cannot display an equipment result from a different accepted frame");
        diagnosis["frameRef"]!["sequence"] = "599";
        diagnosis["validUntilUtc"] = stamp;
        var expired = await Refresh();
        check(expired?["equipmentDiagnosis"] is null && expired?["controlAdvisory"] is null, "expired v3 result stays hidden");
        diagnosis["validUntilUtc"] = expiry;
        await Refresh();
        source.UpstreamOffline = true;
        var offline = await Refresh();
        check(cache.Latest.UpstreamState == "UNAVAILABLE" && offline?["equipmentDiagnosis"] is null && offline?["controlAdvisory"] is null
            && cache.Latest.Devices[0].Observations.Count == observations.Count, "upstream failure clears v3 and preserves observation history");

        source.UpstreamOffline = false;
        var flow = observations.Single(row => row?["signalKey"]?.GetValue<string>() == "actualFlowLpm")!.AsObject();
        flow["quality"] = "GOOD";
        flow["value"] = 1d;
        source.FlowForecast = ReadyForecast(stamp);
        diagnosis["reason"] = null;
        diagnosis["evidence"] = new JsonArray(new JsonObject { ["featureId"] = "flowDeltaLpm", ["value"] = 1, ["unit"] = "L/min" });

        async Task CheckPolicy(string fault, string state, string reason, bool accepted,
            string? kind = null, string? procedure = null, string mode = "SHADOW")
        {
            diagnosis["faultClass"] = fault;
            advisory["mode"] = mode;
            advisory["state"] = state;
            advisory["reason"] = reason;
            advisory["proposalId"] = kind is null ? null : "p-599";
            advisory["action"] = kind is null ? null : new JsonObject { ["kind"] = kind, ["procedureId"] = procedure };
            var result = await Refresh();
            check(cache.Latest.UpstreamState == "CONNECTED" && JsonNode.DeepEquals(result?["equipmentDiagnosis"], diagnosis)
                && JsonNode.DeepEquals(result?["flowForecast"], source.FlowForecast)
                && JsonNode.DeepEquals(result?["controlAdvisory"], accepted ? advisory : null),
                $"advisory projection for {fault} / {state} / {reason} / {kind} / {procedure} / {mode}, expected accepted={accepted}");
        }

        const string review = "EVALUATION_ONLY", reviewReason = "REVIEW_ONLY";
        await CheckPolicy("VALVE_TRACKING_FAULT", review, reviewReason, true, "INSPECT_VALVE", "review-valve-travel");
        await CheckPolicy("SUPPLY_PRESSURE_FAULT", review, reviewReason, true, "INSPECT_SUPPLY", "review-supply-pressure");
        await CheckPolicy("SENSOR_FAULT", review, reviewReason, true, "VERIFY_SENSOR", "verify-instrument-reading");
        await CheckPolicy("DOWNSTREAM_LOAD_CHANGE", review, reviewReason, true, "CHECK_LOAD", "review-downstream-load");
        await CheckPolicy("NORMAL_STEADY", "NO_ACTION", "NORMAL_OPERATION", true);
        await CheckPolicy("NORMAL_SETPOINT_TRANSIENT", "NO_ACTION", "NORMAL_OPERATION", true);
        await CheckPolicy("UNRESOLVED", "BLOCKED", "INSUFFICIENT_EVIDENCE", true);
        await CheckPolicy("SENSOR_FAULT", review, reviewReason, false, "INSPECT_VALVE", "review-valve-travel");
        await CheckPolicy("SENSOR_FAULT", review, reviewReason, false, "VERIFY_SENSOR", "review-valve-travel");
        await CheckPolicy("SENSOR_FAULT", review, reviewReason, false, "INSPECT_VALVE", "verify-instrument-reading");
        await CheckPolicy("SENSOR_FAULT", review, reviewReason, false, "VERIFY_SENSOR", "verify-instrument-reading", "ADVISORY");
        await CheckPolicy("NORMAL_STEADY", "BLOCKED", "INSUFFICIENT_EVIDENCE", false);
        await CheckPolicy("UNRESOLVED", "NO_ACTION", "NORMAL_OPERATION", false);
        await CheckPolicy("SENSOR_FAULT", "NO_ACTION", "NORMAL_OPERATION", false);
        await CheckPolicy("NORMAL_SETPOINT_TRANSIENT", review, reviewReason, false, "VERIFY_SENSOR", "verify-instrument-reading");

        diagnosis["state"] = "WARMING";
        diagnosis["faultClass"] = null;
        diagnosis["reason"] = "WARMUP";
        diagnosis["evidence"] = new JsonArray();
        diagnosis["validUntilUtc"] = null;
        var warming = await Refresh();
        check(JsonNode.DeepEquals(warming?["equipmentDiagnosis"], diagnosis) && warming?["controlAdvisory"] is null,
            "warming diagnosis has no advisory");
    }

    private static void Insert(SqliteConnection database, SqliteTransaction? transaction, string run, int sequence, DateTimeOffset at, double actual, bool expanded)
    {
        var signals = WireValidation.Units.Select(pair => new { signalKey = pair.Key, value = pair.Key switch
        { "setpointFlowLpm" => 10d, "actualFlowLpm" => actual, "supplyPressureKpa" => 500d, "temperatureC" => 25d, _ => 1d }, unit = pair.Value, quality = "GOOD" }).ToList();
        if (expanded) for (var i = 0; i < 504; i++) signals.Add(new { signalKey = "extra-" + i.ToString("D3") + new string('a', 118), value = 1d, unit = "raw-unit", quality = "GOOD" });
        var payload = JsonSerializer.Serialize(new { protocolVersion = "1.1", source = "SIMULATOR", deviceId = "device-1", runId = run, sequence,
            observedAtUtc = at, deviceStateVersion = 1, modeId = "PRODUCTION", signals });
        using var insert = database.CreateCommand(); insert.Transaction = transaction;
        insert.CommandText = "INSERT INTO raw_batches VALUES ('device-1',$run,$sequence,$at,$at,'equipment-1','module-1',$payload)";
        insert.Parameters.AddWithValue("$run", run); insert.Parameters.AddWithValue("$sequence", sequence);
        insert.Parameters.AddWithValue("$at", at.ToString("O")); insert.Parameters.AddWithValue("$payload", payload); insert.ExecuteNonQuery();
    }
}

sealed class SnapshotFactory : IHttpClientFactory
{
    public bool Stale, BadUnit, BadDevice, InvalidCollection, UpstreamOffline;
    public JsonObject? EarlyWarning, FlowForecast, EquipmentDiagnosis, ControlAdvisory;
    public JsonArray? ObservationOverride;
    public DateTimeOffset? SnapshotTime;
    public string CommittedRun = "b8e088cc-712a-4b43-ae5a-9fc49b98ab6b";
    public HttpClient CreateClient(string name) => new(new Handler(this));
    private sealed class Handler(SnapshotFactory owner) : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            if (owner.UpstreamOffline) return Task.FromResult(new HttpResponseMessage(System.Net.HttpStatusCode.ServiceUnavailable));
            var at = (owner.SnapshotTime ?? DateTimeOffset.UtcNow).AddSeconds(owner.Stale ? -4 : 0).ToString("O");
            object result = request.RequestUri!.AbsolutePath switch
            {
                "/v1/health" => new { mode = "EMULATORS" },
                "/v1/devices" => new[] { new { deviceId = "device-1", readOnly = true, source = "SIMULATOR" } },
                "/v1/connections" => new[] { new { deviceId = "device-1", state = "CONNECTED", lastReceivedAtUtc = at, lastSequence = 599, acceptedBatches = 600, rejectedBatches = 0, droppedBatches = 0, pollLatencyMs = .1, reasonCode = (string?)null } },
                "/v1/ingestion" => new[] { new { deviceId = "device-1", equipmentId = "equipment-1", moduleId = "module-1", transport = "replay", archiveEnabled = true, signalCount = 512, acceptedSignalValues = 307200, archiveCommitMs = .1, latestAvailableSequence = 599, pendingBatches = 0, observedLagMs = 0, lastObservedAtUtc = at, lastCommittedRunId = owner.CommittedRun, lastCommittedSequence = 599,
                    collectionStatus = new { collectorMode = "ISOLATED", declaredOrigin = "SYNTHETIC", receiptProvenance = "ACCEPTED",
                        lastReceivedAtUtc = at, receivedAgeMs = 0, freshness = "CURRENT", validUntilUtc = DateTimeOffset.UtcNow.AddSeconds(3).ToString("O"),
                        lastCommittedAtUtc = at, pendingBatches = owner.InvalidCollection ? (object)true : 0, workerStatus = "RUNNING", workerReason = (string?)null } } },
                "/v1/warnings" => Array.Empty<object>(),
                "/v1/devices/device-1/diagnostics" => Diagnostics(owner),
                "/v1/devices/device-1/observations" => (object?)owner.ObservationOverride ?? WireValidation.Units.Select(pair => new { schemaVersion = Aegis.Contracts.Contract.Version,
                    observationId = new string('a', 200), deviceId = owner.BadDevice ? "device-2" : "device-1", signalKey = pair.Key, value = 1d,
                    unit = owner.BadUnit ? "wrong" : pair.Value, observedAtUtc = at, receivedAtUtc = at, quality = "GOOD", deviceStateVersion = 1, modeId = "PRODUCTION" }).ToArray(),
                _ => throw new InvalidOperationException("Unexpected upstream route.")
            };
            return Task.FromResult(new HttpResponseMessage(System.Net.HttpStatusCode.OK)
            { Content = new StringContent(JsonSerializer.Serialize(result), Encoding.UTF8, "application/json") });
        }

        private static JsonObject Diagnostics(SnapshotFactory owner)
        {
            var fields = new JsonObject { ["deviceId"] = "device-1", ["enabled"] = false, ["modelVersion"] = null,
                ["evaluation"] = "INSUFFICIENT_DATA", ["sampleCount"] = 0, ["flowErrorEwmaLpm"] = null, ["issues"] = new JsonArray() };
            if (owner.EarlyWarning is not null) fields["earlyWarning"] = owner.EarlyWarning.DeepClone();
            if (owner.FlowForecast is not null) fields["flowForecast"] = owner.FlowForecast.DeepClone();
            if (owner.EquipmentDiagnosis is not null) fields["equipmentDiagnosis"] = owner.EquipmentDiagnosis.DeepClone();
            if (owner.ControlAdvisory is not null) fields["controlAdvisory"] = owner.ControlAdvisory.DeepClone();
            return fields;
        }
    }
}
