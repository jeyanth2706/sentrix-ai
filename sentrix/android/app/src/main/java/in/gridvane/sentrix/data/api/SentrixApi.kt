package `in`.gridvane.sentrix.data.api

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import retrofit2.http.*

/**
 * SentriX AI REST contract.
 *
 * Tenancy travels in the bearer token — no org id appears in any path, so a
 * compromised client cannot reach another tenant by editing a URL.
 */
interface SentrixApi {

    // ---- auth -------------------------------------------------------------
    @POST("api/v1/auth/login")
    suspend fun login(@Body body: LoginRequest): TokenPair

    @POST("api/v1/auth/otp/request")
    suspend fun requestOtp(@Body body: OtpRequest): SimpleResponse

    @POST("api/v1/auth/otp/verify")
    suspend fun verifyOtp(@Body body: OtpVerify): TokenPair

    @POST("api/v1/auth/refresh")
    suspend fun refresh(@Body body: RefreshRequest): TokenPair

    @GET("api/v1/auth/me")
    suspend fun me(): CurrentUser

    // ---- estate -----------------------------------------------------------
    @GET("api/v1/sites")
    suspend fun sites(): PageOf<Site>

    @GET("api/v1/sites/{id}/health")
    suspend fun siteHealth(@Path("id") id: String): HealthScore

    @GET("api/v1/devices")
    suspend fun devices(
        @Query("site_id") siteId: String? = null,
        @Query("state") state: String? = null,
    ): PageOf<Device>

    @GET("api/v1/devices/{id}/diagnose")
    suspend fun diagnose(@Path("id") id: String): Diagnostic

    @GET("api/v1/channels")
    suspend fun channels(@Query("site_id") siteId: String? = null): PageOf<Channel>

    // ---- intelligence -----------------------------------------------------
    @GET("api/v1/copilot/brief")
    suspend fun dailyBrief(): DailyBrief

    @POST("api/v1/copilot/messages")
    suspend fun copilot(@Body body: CopilotRequest): CopilotResponse

    @POST("api/v1/search/natural")
    suspend fun search(@Body body: SearchRequest): SearchResponse

    @GET("api/v1/events")
    suspend fun events(
        @Query("from") from: String? = null,
        @Query("severity") severity: String? = null,
    ): PageOf<Event>

    @POST("api/v1/events/{id}/feedback")
    suspend fun feedback(@Path("id") id: String, @Body body: FeedbackRequest): SimpleResponse

    // ---- incidents --------------------------------------------------------
    @GET("api/v1/incidents")
    suspend fun incidents(
        @Query("state") state: String? = null,
        @Query("severity") severity: String? = null,
        @Query("site_id") siteId: String? = null,
        @Query("channel_id") channelId: String? = null,
        @Query("since") since: String? = null,
        @Query("until") until: String? = null,
        @Query("limit") limit: Int? = null,
    ): PageOf<Incident>

    @GET("api/v1/incidents/{id}")
    suspend fun incident(@Path("id") id: String): Incident

    /** Bare array, not a page envelope — the server returns the whole chain. */
    @GET("api/v1/incidents/{id}/timeline")
    suspend fun incidentTimeline(@Path("id") id: String): List<TimelineEntry>

    @GET("api/v1/incidents/{id}/events")
    suspend fun incidentEvents(@Path("id") id: String): List<Event>

    @PATCH("api/v1/incidents/{id}")
    suspend fun updateIncident(@Path("id") id: String, @Body body: IncidentUpdate): Incident

    // ---- notifications ----------------------------------------------------
    @GET("api/v1/notifications")
    suspend fun notifications(
        @Query("unread_only") unreadOnly: Boolean? = null,
        @Query("severity") severity: String? = null,
        @Query("incident_id") incidentId: String? = null,
        @Query("limit") limit: Int? = null,
    ): PageOf<Notification>

    @GET("api/v1/notifications/counts")
    suspend fun notificationCounts(): NotificationCounts

    @POST("api/v1/notifications/{id}/read")
    suspend fun markNotificationRead(@Path("id") id: String): Notification

    @POST("api/v1/notifications/read-all")
    suspend fun markAllNotificationsRead(): MarkAllReadResponse

    // ---- compliance -------------------------------------------------------
    @GET("api/v1/compliance/posture")
    suspend fun compliancePosture(): CompliancePosture
}

// ============================================================ DTOs
@Serializable data class LoginRequest(val email: String? = null, val phone: String? = null, val password: String, @SerialName("mfa_code") val mfaCode: String? = null)
@Serializable data class OtpRequest(val phone: String)
@Serializable data class OtpVerify(val phone: String, val code: String)
@Serializable data class RefreshRequest(@SerialName("refresh_token") val refreshToken: String)
@Serializable data class SimpleResponse(val ok: Boolean = true, val message: String? = null)

@Serializable
data class TokenPair(
    @SerialName("access_token") val accessToken: String,
    @SerialName("refresh_token") val refreshToken: String,
    @SerialName("expires_in") val expiresIn: Int = 900,
    @SerialName("mfa_required") val mfaRequired: Boolean = false,
)

@Serializable
data class CurrentUser(
    val id: String,
    @SerialName("full_name") val fullName: String,
    val email: String? = null,
    val phone: String? = null,
    @SerialName("org_id") val orgId: String? = null,
    @SerialName("org_name") val orgName: String? = null,
    val roles: List<String> = emptyList(),
    val permissions: List<String> = emptyList(),
    @SerialName("preferred_language") val preferredLanguage: String = "en",
)

@Serializable data class PageOf<T>(val data: List<T> = emptyList(), @SerialName("has_more") val hasMore: Boolean = false, @SerialName("next_cursor") val nextCursor: String? = null)

@Serializable
data class HealthScore(
    val score: Int, val grade: String,
    val components: Map<String, Int>? = null,
    @SerialName("weakest_component") val weakestComponent: String? = null,
)

@Serializable data class SiteCounts(val devices: Int = 0, @SerialName("channels_connected") val channelsConnected: Int = 0, @SerialName("channels_ai") val channelsAi: Int = 0)

@Serializable
data class Site(
    val id: String, val name: String, val code: String? = null,
    val vertical: String? = null, val languages: List<String> = listOf("en"),
    val counts: SiteCounts = SiteCounts(), val health: HealthScore? = null,
)

@Serializable data class DeviceIdentity(val manufacturer: String? = null, val model: String? = null, @SerialName("oem_lineage") val oemLineage: String? = null, val firmware: String? = null)
@Serializable data class AdapterInfo(val id: String, val version: String, val quirks: List<String> = emptyList())
@Serializable data class ErCompliance(val status: String = "unknown", val note: String? = null)

@Serializable
data class Device(
    val id: String,
    @SerialName("site_id") val siteId: String,
    @SerialName("display_name") val displayName: String,
    val kind: String, val identity: DeviceIdentity,
    @SerialName("ip_address") val ipAddress: String? = null,
    val adapter: AdapterInfo? = null, val state: String,
    @SerialName("last_seen_at") val lastSeenAt: String? = null,
    @SerialName("channel_count") val channelCount: Int = 0,
    @SerialName("cred_is_weak") val credIsWeak: Boolean = false,
    val compliance: ErCompliance? = null,
)

@Serializable data class StreamProfile(val codec: String = "H264", val width: Int = 0, val height: Int = 0, val fps: Int = 0, val resolution: String? = null, @SerialName("meets_ai_minimum") val meetsAiMinimum: Boolean = true)

@Serializable
data class Channel(
    val id: String, @SerialName("device_id") val deviceId: String,
    @SerialName("display_name") val displayName: String,
    @SerialName("main_stream") val mainStream: StreamProfile? = null,
    @SerialName("sub_stream") val subStream: StreamProfile? = null,
    @SerialName("is_ptz") val isPtz: Boolean = false,
    @SerialName("ai_enabled") val aiEnabled: Boolean = false,
    @SerialName("health_score") val healthScore: Int? = null,
)

@Serializable data class AttentionItem(val kind: String, val severity: String, val title: String, val detail: String, @SerialName("device_id") val deviceId: String? = null)

@Serializable
data class DailyBrief(
    val headline: String,
    @SerialName("site_count") val siteCount: Int = 0,
    @SerialName("overnight_events") val overnightEvents: Int = 0,
    @SerialName("critical_events") val criticalEvents: Int = 0,
    @SerialName("devices_offline") val devicesOffline: Int = 0,
    @SerialName("predictions_open") val predictionsOpen: Int = 0,
    @SerialName("attention_items") val attentionItems: List<AttentionItem> = emptyList(),
    /** "Nothing unusual happened" is as valuable as an alert. */
    val reassurance: String? = null,
)

@Serializable data class CopilotRequest(val message: String, val language: String? = null)
@Serializable data class Citation(val kind: String, val label: String, val value: String? = null)
@Serializable data class ActionRequest(val action: String, val description: String, @SerialName("resource_id") val resourceId: String, val risk: String = "low")

@Serializable
data class CopilotResponse(
    @SerialName("conversation_id") val conversationId: String,
    val message: String,
    val citations: List<Citation> = emptyList(),
    @SerialName("tools_called") val toolsCalled: List<String> = emptyList(),
    @SerialName("action_requests") val actionRequests: List<ActionRequest> = emptyList(),
    @SerialName("took_ms") val tookMs: Int = 0,
)

@Serializable data class SearchRequest(val query: String, val language: String? = null, val limit: Int = 30)
@Serializable data class Interpretation(@SerialName("text_en") val textEn: String, @SerialName("text_local") val textLocal: String? = null)
@Serializable data class SearchResult(@SerialName("track_id") val trackId: String, @SerialName("channel_name") val channelName: String? = null, @SerialName("occurred_at") val occurredAt: String, @SerialName("match_score") val matchScore: Double, @SerialName("matched_on") val matchedOn: List<String> = emptyList(), @SerialName("thumb_url") val thumbUrl: String? = null)

@Serializable
data class SearchResponse(
    val interpretation: Interpretation,
    val results: List<SearchResult> = emptyList(),
    /** What the search could NOT evaluate. Always shown to the user. */
    val caveats: List<String> = emptyList(),
    val total: Int = 0,
    @SerialName("took_ms") val tookMs: Int = 0,
)

@Serializable
data class Event(
    val id: String, @SerialName("channel_name") val channelName: String? = null,
    @SerialName("skill_id") val skillId: String,
    @SerialName("occurred_at") val occurredAt: String,
    val severity: String, val confidence: Double,
    @SerialName("confidence_label") val confidenceLabel: String? = null,
    val explanation: String? = null,
    @SerialName("verified_by_vlm") val verifiedByVlm: Boolean = false,
    val feedback: String? = null,
)

@Serializable data class FeedbackRequest(val verdict: String, val reason: String? = null)
@Serializable data class DiagnosticCheck(val name: String, val passed: Boolean, val detail: String)
@Serializable data class ProbableCause(val cause: String, val confidence: String, val evidence: String)

@Serializable
data class Diagnostic(
    @SerialName("device_name") val deviceName: String, val symptom: String,
    @SerialName("duration_human") val durationHuman: String? = null,
    val checks: List<DiagnosticCheck> = emptyList(),
    @SerialName("probable_causes") val probableCauses: List<ProbableCause> = emptyList(),
    @SerialName("recommended_actions") val recommendedActions: List<String> = emptyList(),
    @SerialName("correlated_devices") val correlatedDevices: List<String> = emptyList(),
)

@Serializable
data class CompliancePosture(
    val score: Int, val grade: String,
    @SerialName("weak_credential_devices") val weakCredentialDevices: Int = 0,
    @SerialName("days_to_deadline") val daysToDeadline: Int = 0,
    val gaps: List<String> = emptyList(),
    @SerialName("next_actions") val nextActions: List<String> = emptyList(),
)

@Serializable
data class Incident(
    val id: String,
    @SerialName("site_id") val siteId: String,
    val reference: String,
    val title: String,
    val summary: String? = null,
    val severity: String,
    /** One of the server's states: new, acknowledged, investigating,
     *  resolved, false_positive, closed. The client never invents others. */
    val state: String,
    @SerialName("event_count") val eventCount: Int = 0,
    @SerialName("first_event_at") val firstEventAt: String? = null,
    @SerialName("last_event_at") val lastEventAt: String? = null,
    val channels: List<String> = emptyList(),
    @SerialName("assignee_id") val assigneeId: String? = null,
    @SerialName("acknowledged_at") val acknowledgedAt: String? = null,
    @SerialName("resolved_at") val resolvedAt: String? = null,
    @SerialName("resolution_note") val resolutionNote: String? = null,
    @SerialName("escalation_level") val escalationLevel: Int = 0,
    @SerialName("legal_hold") val legalHold: Boolean = false,
    @SerialName("created_at") val createdAt: String? = null,
)

@Serializable
data class IncidentUpdate(
    val state: String? = null,
    @SerialName("assignee_id") val assigneeId: String? = null,
    @SerialName("resolution_note") val resolutionNote: String? = null,
    val severity: String? = null,
)

/** One rung of the event -> incident -> notification -> action -> resolution chain. */
@Serializable
data class TimelineEntry(
    val at: String,
    val kind: String,
    val title: String,
    val detail: String? = null,
    @SerialName("actor_id") val actorId: String? = null,
    @SerialName("ref_id") val refId: String? = null,
)

@Serializable
data class Notification(
    val id: String,
    val channel: String,
    val title: String,
    val body: String? = null,
    val severity: String = "medium",
    @SerialName("deep_link") val deepLink: String? = null,
    @SerialName("event_id") val eventId: String? = null,
    @SerialName("incident_id") val incidentId: String? = null,
    /** queued | sent | delivered | failed | provider_not_configured.
     *  Displayed verbatim: the app never implies a delivery that did not happen. */
    val status: String = "queued",
    val provider: String? = null,
    val attempts: Int = 0,
    @SerialName("sent_at") val sentAt: String? = null,
    @SerialName("delivered_at") val deliveredAt: String? = null,
    @SerialName("read_at") val readAt: String? = null,
    @SerialName("failed_reason") val failedReason: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
)

@Serializable data class NotificationCounts(val unread: Int = 0, val total: Int = 0)
@Serializable data class MarkAllReadResponse(val updated: Int = 0)

/** RFC 9457 Problem Details. `hints` carry the operator's next action. */
@Serializable
data class Problem(
    val title: String = "Error", val status: Int = 500,
    val code: String = "UNKNOWN", val detail: String = "",
    @SerialName("request_id") val requestId: String? = null,
    val hints: List<String> = emptyList(),
)
