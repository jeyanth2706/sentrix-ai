package `in`.gridvane.sentrix.ui.incidents

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import `in`.gridvane.sentrix.data.api.Notification
import `in`.gridvane.sentrix.data.api.TimelineEntry
import `in`.gridvane.sentrix.ui.theme.StateColors

/**
 * Incident detail: what happened, who was told, what was done.
 *
 * The notification section shows the real delivery status, including
 * "not sent — no provider configured". A guard must never be left believing a
 * supervisor was paged when nothing left the device.
 */
@Composable
fun IncidentDetailScreen(
    incidentId: String,
    onBack: () -> Unit,
    vm: IncidentDetailViewModel = hiltViewModel(),
) {
    val state by vm.state.collectAsStateWithLifecycle()
    var note by remember { mutableStateOf("") }

    LaunchedEffect(incidentId) { vm.load(incidentId) }

    if (state.loading && state.incident == null) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            CircularProgressIndicator()
        }
        return
    }

    val incident = state.incident
    if (incident == null) {
        Box(Modifier.fillMaxSize().padding(32.dp), contentAlignment = Alignment.Center) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text(state.error ?: "This incident could not be loaded.")
                Spacer(Modifier.height(12.dp))
                OutlinedButton(onClick = onBack) { Text("Back") }
            }
        }
        return
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Column {
            Text(
                incident.reference,
                fontSize = 11.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Spacer(Modifier.height(4.dp))
            Text(incident.title, style = MaterialTheme.typography.headlineSmall)
            incident.summary?.let {
                Spacer(Modifier.height(6.dp))
                Text(it, style = MaterialTheme.typography.bodyMedium)
            }
            Spacer(Modifier.height(10.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    Modifier.size(8.dp).clip(CircleShape)
                        .background(severityColour(incident.severity))
                )
                Spacer(Modifier.width(6.dp))
                Text(
                    "${incident.severity.replaceFirstChar { it.uppercase() }} · ${stateLabel(incident.state)}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (incident.escalationLevel > 0) {
                Spacer(Modifier.height(4.dp))
                Text(
                    "Escalated ${incident.escalationLevel} time" +
                        if (incident.escalationLevel == 1) "" else "s",
                    style = MaterialTheme.typography.bodySmall,
                    color = StateColors.Warn,
                )
            }
        }

        state.error?.let {
            Card(
                colors = CardDefaults.cardColors(
                    containerColor = StateColors.Error.copy(alpha = 0.12f),
                ),
            ) { Text(it, Modifier.padding(16.dp), style = MaterialTheme.typography.bodySmall) }
        }

        if (incident.state in OPEN_STATES) {
            Card {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text("Act on this incident", fontWeight = FontWeight.Medium)
                    NoteField(note) { note = it }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (incident.state == "new") {
                            OutlinedButton(
                                onClick = vm::acknowledge,
                                enabled = !state.acting,
                                modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                            ) { Text("Acknowledge") }
                        }
                        if (incident.state != "investigating") {
                            OutlinedButton(
                                onClick = vm::investigate,
                                enabled = !state.acting,
                                modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                            ) { Text("Investigating") }
                        }
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            onClick = { vm.resolve(note.ifBlank { null }) },
                            enabled = !state.acting,
                            modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                        ) { Text("Resolve") }
                        OutlinedButton(
                            onClick = { vm.dismiss(note.ifBlank { null }) },
                            enabled = !state.acting,
                            modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                        ) { Text("False alarm") }
                    }
                }
            }
        }

        Card {
            Column(Modifier.padding(16.dp)) {
                Text("What happened", fontWeight = FontWeight.Medium)
                Spacer(Modifier.height(12.dp))
                if (state.timeline.isEmpty()) {
                    Text(
                        "No timeline entries recorded.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    state.timeline.forEach { TimelineRow(it) }
                }
            }
        }

        Card {
            Column(Modifier.padding(16.dp)) {
                Text("Who was notified", fontWeight = FontWeight.Medium)
                Spacer(Modifier.height(12.dp))
                if (state.notifications.isEmpty()) {
                    Text(
                        "No notifications were raised for this incident.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    state.notifications.forEach { NotificationRow(it) }
                }
            }
        }

        Card {
            Column(Modifier.padding(16.dp)) {
                Text("Detections (${state.events.size})", fontWeight = FontWeight.Medium)
                Spacer(Modifier.height(12.dp))
                state.events.forEach { event ->
                    Column(Modifier.padding(bottom = 10.dp)) {
                        Text(event.channelName ?: "Camera", style = MaterialTheme.typography.bodyMedium)
                        event.explanation?.let {
                            Text(
                                it,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Text(
                            // Never a raw score.
                            event.confidenceLabel ?: "Confidence not recorded",
                            fontSize = 11.sp,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(8.dp))
    }
}

@Composable
private fun NoteField(value: String, onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        placeholder = { Text("What did you find? (optional)") },
        singleLine = false,
        modifier = Modifier.fillMaxWidth(),
    )
}

@Composable
private fun TimelineRow(entry: TimelineEntry) {
    Row(Modifier.padding(bottom = 12.dp)) {
        Box(
            Modifier.padding(top = 6.dp).size(8.dp).clip(CircleShape)
                .background(kindColour(entry.kind))
        )
        Spacer(Modifier.width(10.dp))
        Column {
            Text(entry.title, style = MaterialTheme.typography.bodyMedium)
            entry.detail?.let {
                Text(
                    it,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Text(
                "${entry.kind.replaceFirstChar { it.uppercase() }} · ${entry.at}",
                fontSize = 11.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun NotificationRow(n: Notification) {
    Row(
        Modifier.fillMaxWidth().padding(bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            n.channel.replace('_', ' '),
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.weight(1f),
        )
        Text(
            deliveryLabel(n.status),
            style = MaterialTheme.typography.bodySmall,
            color = when (n.status) {
                "delivered", "sent" -> StateColors.Ok
                "queued" -> MaterialTheme.colorScheme.onSurfaceVariant
                else -> StateColors.Warn
            },
        )
    }
}

private fun kindColour(kind: String) = when (kind) {
    "event" -> StateColors.Offline
    "incident" -> StateColors.Warn
    "notification" -> StateColors.Ai
    "action", "resolution" -> StateColors.Ok
    else -> StateColors.Offline
}

/** Honest wording. "Queued" is not "sent" and "sent" is not "delivered". */
internal fun deliveryLabel(status: String) = when (status) {
    "delivered" -> "Delivered"
    "sent" -> "Sent"
    "queued" -> "Waiting to send"
    "failed" -> "Failed to send"
    "provider_not_configured" -> "Not sent — no provider configured"
    else -> status.replace('_', ' ')
}
