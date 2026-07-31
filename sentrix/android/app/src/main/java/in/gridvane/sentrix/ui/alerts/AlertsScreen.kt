package `in`.gridvane.sentrix.ui.alerts

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import dagger.hilt.android.lifecycle.HiltViewModel
import `in`.gridvane.sentrix.data.api.Event
import `in`.gridvane.sentrix.data.api.FeedbackRequest
import `in`.gridvane.sentrix.data.api.SentrixApi
import `in`.gridvane.sentrix.data.db.SentrixDatabase
import `in`.gridvane.sentrix.ui.theme.StateColors
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import javax.inject.Inject

data class AlertsState(
    val loading: Boolean = true,
    val events: List<Event> = emptyList(),
    val offline: Boolean = false,
)

@HiltViewModel
class AlertsViewModel @Inject constructor(
    private val api: SentrixApi,
    private val db: SentrixDatabase,
) : ViewModel() {

    private val _state = MutableStateFlow(AlertsState())
    val state: StateFlow<AlertsState> = _state.asStateFlow()

    init { refresh() }

    fun refresh() = viewModelScope.launch {
        runCatching { api.events() }
            .onSuccess { page ->
                _state.update { it.copy(events = page.data, loading = false, offline = false) }
            }
            .onFailure {
                _state.update { it.copy(loading = false, offline = true) }
            }
    }

    /**
     * One tap. Optimistic locally, queued if offline.
     *
     * A "wrong" verdict immediately raises this camera's threshold server-side
     * and enters the hard-negative queue — feedback never auto-trains a model.
     */
    fun feedback(event: Event, verdict: String) = viewModelScope.launch {
        _state.update { s ->
            s.copy(events = s.events.map {
                if (it.id == event.id) it.copy(feedback = verdict) else it
            })
        }
        db.eventDao().markFeedbackLocally(event.id, verdict)
        runCatching { api.feedback(event.id, FeedbackRequest(verdict)) }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AlertsScreen(vm: AlertsViewModel = hiltViewModel()) {
    val state by vm.state.collectAsStateWithLifecycle()

    if (!state.loading && state.events.isEmpty()) {
        // Silence must never be ambiguous.
        Box(Modifier.fillMaxSize().padding(32.dp), contentAlignment = Alignment.Center) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text("Nothing unusual", style = MaterialTheme.typography.headlineSmall,
                     color = StateColors.Ok)
                Spacer(Modifier.height(8.dp))
                Text(
                    "No alerts in this period. Your cameras are being watched.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        return
    }

    LazyColumn(
        Modifier.fillMaxSize().padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item { Spacer(Modifier.height(8.dp)) }
        items(state.events, key = { it.id }) { event ->
            EventCard(event, onFeedback = { verdict -> vm.feedback(event, verdict) })
        }
        item { Spacer(Modifier.height(16.dp)) }
    }
}

@Composable
private fun EventCard(event: Event, onFeedback: (String) -> Unit) {
    val tone = when (event.severity) {
        "critical" -> StateColors.Crit
        "high" -> StateColors.Error
        "medium" -> StateColors.Warn
        else -> StateColors.Offline
    }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    Modifier.size(8.dp).clip(RoundedCornerShape(4.dp)).background(tone)
                )
                Spacer(Modifier.width(8.dp))
                Text(event.channelName ?: "Camera", fontWeight = FontWeight.Medium)
                Spacer(Modifier.weight(1f))
                if (event.verifiedByVlm) {
                    // Second-stage verification is why fire alerts can be trusted.
                    Text("verified", fontSize = 10.sp, color = StateColors.Ai)
                }
            }

            event.explanation?.let {
                Spacer(Modifier.height(8.dp))
                // Plain language, never "motion detected".
                Text(it, style = MaterialTheme.typography.bodyMedium)
            }

            Spacer(Modifier.height(6.dp))
            Text(
                // Never show a raw confidence score to an operator.
                event.confidenceLabel ?: confidenceWord(event.confidence),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            Spacer(Modifier.height(12.dp))
            if (event.feedback == null) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        onClick = { onFeedback("correct") },
                        modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                    ) { Text("Correct") }
                    OutlinedButton(
                        onClick = { onFeedback("wrong") },
                        modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                    ) { Text("Wrong") }
                }
            } else {
                Text(
                    if (event.feedback == "wrong")
                        "Marked wrong — this camera's threshold has been raised."
                    else "Marked correct. Thank you.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

private fun confidenceWord(c: Double): String = when {
    c >= 0.90 -> "Very likely accurate"
    c >= 0.75 -> "Likely accurate"
    c >= 0.60 -> "Possibly accurate"
    else -> "Uncertain"
}
