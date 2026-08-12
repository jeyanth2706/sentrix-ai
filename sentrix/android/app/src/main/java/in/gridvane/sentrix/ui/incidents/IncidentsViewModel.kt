package `in`.gridvane.sentrix.ui.incidents

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dagger.hilt.android.lifecycle.HiltViewModel
import `in`.gridvane.sentrix.data.api.Event
import `in`.gridvane.sentrix.data.api.Incident
import `in`.gridvane.sentrix.data.api.IncidentUpdate
import `in`.gridvane.sentrix.data.api.Notification
import `in`.gridvane.sentrix.data.api.SentrixApi
import `in`.gridvane.sentrix.data.api.TimelineEntry
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import javax.inject.Inject

/** Open states, mirroring the server's lifecycle. The client invents none. */
val OPEN_STATES = setOf("new", "acknowledged", "investigating")

data class IncidentsState(
    val loading: Boolean = true,
    val incidents: List<Incident> = emptyList(),
    /** Null when the last refresh succeeded. Never a silent failure. */
    val error: String? = null,
    val severity: String? = null,
    val openOnly: Boolean = true,
)

/**
 * Incident list.
 *
 * There is deliberately no local seed data: if the server cannot be reached
 * the screen says so. A security app that shows invented incidents — or hides
 * the fact that it is stale — is worse than one that shows nothing.
 */
@HiltViewModel
class IncidentsViewModel @Inject constructor(
    private val api: SentrixApi,
) : ViewModel() {

    private val _state = MutableStateFlow(IncidentsState())
    val state: StateFlow<IncidentsState> = _state.asStateFlow()

    init { refresh() }

    fun setSeverity(value: String?) {
        _state.update { it.copy(severity = value) }
        refresh()
    }

    fun setOpenOnly(value: Boolean) {
        _state.update { it.copy(openOnly = value) }
        refresh()
    }

    fun refresh() = viewModelScope.launch {
        val s = _state.value
        _state.update { it.copy(loading = true) }
        runCatching {
            // "Open" is three states server-side, and the list endpoint takes a
            // single state, so the filter is applied after fetching rather than
            // by issuing three requests.
            api.incidents(severity = s.severity, limit = 50)
        }.onSuccess { page ->
            val rows = if (s.openOnly) page.data.filter { it.state in OPEN_STATES } else page.data
            _state.update { it.copy(incidents = rows, loading = false, error = null) }
        }.onFailure { e ->
            _state.update {
                it.copy(
                    loading = false,
                    error = e.message ?: "Could not reach the server.",
                )
            }
        }
    }
}

data class IncidentDetailState(
    val loading: Boolean = true,
    val incident: Incident? = null,
    val timeline: List<TimelineEntry> = emptyList(),
    val events: List<Event> = emptyList(),
    val notifications: List<Notification> = emptyList(),
    val acting: Boolean = false,
    val error: String? = null,
)

@HiltViewModel
class IncidentDetailViewModel @Inject constructor(
    private val api: SentrixApi,
) : ViewModel() {

    private val _state = MutableStateFlow(IncidentDetailState())
    val state: StateFlow<IncidentDetailState> = _state.asStateFlow()
    private var incidentId: String? = null

    fun load(id: String) {
        incidentId = id
        viewModelScope.launch {
            _state.update { it.copy(loading = true) }
            runCatching {
                val incident = api.incident(id)
                val timeline = runCatching { api.incidentTimeline(id) }.getOrDefault(emptyList())
                val events = runCatching { api.incidentEvents(id) }.getOrDefault(emptyList())
                val notes = runCatching {
                    api.notifications(incidentId = id, limit = 50).data
                }.getOrDefault(emptyList())
                IncidentDetailState(
                    loading = false, incident = incident, timeline = timeline,
                    events = events, notifications = notes,
                )
            }.onSuccess { loaded -> _state.value = loaded }
                .onFailure { e ->
                    _state.update {
                        it.copy(loading = false, error = e.message ?: "Could not load this incident.")
                    }
                }
        }
    }

    fun acknowledge() = transition("acknowledged", null)
    fun investigate() = transition("investigating", null)
    fun resolve(note: String?) = transition("resolved", note)
    fun dismiss(note: String?) = transition("false_positive", note)

    /**
     * All four actions are the same PATCH. The server owns the transition
     * table and rejects illegal moves; a refusal is shown to the user rather
     * than hidden, because it usually means somebody else already acted.
     */
    private fun transition(state: String, note: String?) = viewModelScope.launch {
        val id = incidentId ?: return@launch
        _state.update { it.copy(acting = true, error = null) }
        runCatching {
            api.updateIncident(id, IncidentUpdate(state = state, resolutionNote = note))
        }.onSuccess {
            _state.update { s -> s.copy(acting = false) }
            load(id)
        }.onFailure { e ->
            _state.update {
                it.copy(acting = false, error = e.message ?: "The server refused that change.")
            }
        }
    }
}
