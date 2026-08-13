package `in`.gridvane.sentrix.ui.incidents

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import `in`.gridvane.sentrix.data.api.Incident
import `in`.gridvane.sentrix.ui.theme.StateColors

/**
 * Incident list — the guard's working queue.
 *
 * Everything on screen came from the API. When the estate is quiet the screen
 * says so plainly; when the server is unreachable it says that instead, and
 * never conflates the two.
 */
@Composable
fun IncidentsScreen(
    onOpen: (String) -> Unit,
    vm: IncidentsViewModel = hiltViewModel(),
) {
    val state by vm.state.collectAsStateWithLifecycle()

    Column(Modifier.fillMaxSize()) {
        FilterRow(
            severity = state.severity,
            openOnly = state.openOnly,
            onSeverity = vm::setSeverity,
            onOpenOnly = vm::setOpenOnly,
        )

        state.error?.let { message ->
            Card(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                colors = CardDefaults.cardColors(containerColor = StateColors.Error.copy(alpha = 0.12f)),
            ) {
                Column(Modifier.padding(16.dp)) {
                    Text("Could not load incidents", fontWeight = FontWeight.Medium)
                    Spacer(Modifier.height(4.dp))
                    Text(message, style = MaterialTheme.typography.bodySmall)
                    Spacer(Modifier.height(12.dp))
                    OutlinedButton(onClick = vm::refresh) { Text("Retry") }
                }
            }
        }

        when {
            state.loading && state.incidents.isEmpty() -> {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator()
                }
            }
            state.incidents.isEmpty() && state.error == null -> {
                Box(Modifier.fillMaxSize().padding(32.dp), contentAlignment = Alignment.Center) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(
                            if (state.openOnly) "No open incidents" else "No incidents",
                            style = MaterialTheme.typography.headlineSmall,
                            color = StateColors.Ok,
                        )
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "Nothing needs your attention right now.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            else -> {
                LazyColumn(
                    Modifier.fillMaxSize().padding(horizontal = 16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    items(state.incidents, key = { it.id }) { incident ->
                        IncidentCard(incident) { onOpen(incident.id) }
                    }
                    item { Spacer(Modifier.height(16.dp)) }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun FilterRow(
    severity: String?,
    openOnly: Boolean,
    onSeverity: (String?) -> Unit,
    onOpenOnly: (Boolean) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().padding(16.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        FilterChip(
            selected = openOnly,
            onClick = { onOpenOnly(!openOnly) },
            label = { Text("Open only") },
        )
        listOf("critical", "high").forEach { level ->
            FilterChip(
                selected = severity == level,
                onClick = { onSeverity(if (severity == level) null else level) },
                label = { Text(level.replaceFirstChar { it.uppercase() }) },
            )
        }
    }
}

@Composable
private fun IncidentCard(incident: Incident, onClick: () -> Unit) {
    Card(Modifier.fillMaxWidth().clickable(onClick = onClick)) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    Modifier.size(8.dp).clip(RoundedCornerShape(4.dp))
                        .background(severityColour(incident.severity))
                )
                Spacer(Modifier.width(8.dp))
                Text(incident.title, fontWeight = FontWeight.Medium, modifier = Modifier.weight(1f))
            }
            Spacer(Modifier.height(6.dp))
            Text(
                incident.reference,
                fontSize = 11.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            incident.summary?.let {
                Spacer(Modifier.height(6.dp))
                Text(it, style = MaterialTheme.typography.bodyMedium)
            }
            Spacer(Modifier.height(10.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    stateLabel(incident.state),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.weight(1f))
                Text(
                    "${incident.eventCount} detection" + if (incident.eventCount == 1) "" else "s",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

internal fun severityColour(severity: String) = when (severity) {
    "critical" -> StateColors.Crit
    "high" -> StateColors.Error
    "medium" -> StateColors.Warn
    "low" -> StateColors.Ok
    else -> StateColors.Offline
}

internal fun stateLabel(state: String) = when (state) {
    "new" -> "Needs attention"
    "acknowledged" -> "Acknowledged"
    "investigating" -> "Being investigated"
    "resolved" -> "Resolved"
    "false_positive" -> "Dismissed as false alarm"
    "closed" -> "Closed"
    else -> state.replace('_', ' ')
}
